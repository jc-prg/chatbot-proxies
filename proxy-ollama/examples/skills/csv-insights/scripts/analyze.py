"""Profile a CSV file and print compact JSON statistics (input for render.js).

Usage: analyze.py <csv path> [--sep SEP] [--out STATS_PATH]

Paths are relative to the workspace root. They are looked up in the live workspace (MCP_WORKSPACE, if the key
mounts it), then in the copied workspace_root ('workspace/' next to the skill folder), then in the skill folder.
--out writes the JSON into the live workspace instead of printing it.
"""

import argparse
import csv
import json
import math
import os
import sys
import warnings

import pandas as pd

MAX_ROWS = 200_000
MAX_COLUMNS = 25
TOP_VALUES = 3
MAX_CORRELATIONS = 10
STRONG_CORRELATION = 0.7
DATE_PARSE_RATE = 0.9

SKILL_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LIVE = os.environ.get("MCP_WORKSPACE")
COPY = os.path.join(os.path.dirname(SKILL_DIR), "workspace")


def fail(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(2)


def resolve(path: str) -> str:
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    candidates = []
    if LIVE:
        candidates.append(os.path.join(LIVE, *parts))
    # the copy holds only workspace_root, so try the path with leading folders removed as well
    candidates += [os.path.join(COPY, *parts[i:]) for i in range(len(parts))]
    candidates.append(os.path.join(SKILL_DIR, *parts))
    for c in candidates:
        if os.path.isfile(c):
            return c
    fail(f"file not found: {path} (pass the folder that contains it as workspace_root)")


def num(x, digits: int = 4):
    """JSON-friendly number with a few significant digits; NaN/inf -> None."""
    if x is None:
        return None
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    if f == int(f) and abs(f) < 1e15:
        return int(f)
    return float(f"{f:.{digits}g}")


def detect_separator(path: str) -> str:
    with open(path, "r", encoding="utf-8", errors="replace", newline="") as fh:
        sample = fh.read(65536)
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def numeric_stats(s: pd.Series) -> dict:
    s = s.dropna()
    if s.empty:
        return {}
    q1, q3 = s.quantile(0.25), s.quantile(0.75)
    iqr = q3 - q1
    outliers = int(((s < q1 - 1.5 * iqr) | (s > q3 + 1.5 * iqr)).sum()) if iqr > 0 else 0
    return {"min": num(s.min()), "max": num(s.max()), "mean": num(s.mean()), "median": num(s.median()),
            "std": num(s.std()), "skew": num(s.skew(), 3), "zeros": int((s == 0).sum()), "outliers": outliers}


def try_dates(s: pd.Series):
    values = s.dropna().astype(str)
    if values.empty or values.str.fullmatch(r"-?\d+(\.\d+)?").all():
        return None          # plain numbers are not dates
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        parsed = pd.to_datetime(values, errors="coerce", format="mixed")
    if parsed.notna().mean() < DATE_PARSE_RATE:
        return None
    return parsed


def column_profile(name: str, s: pd.Series) -> dict:
    n = len(s)
    missing = int(s.isna().sum())
    non_null = n - missing
    info = {"name": str(name), "missing": missing, "missing_pct": num(100 * missing / n if n else 0, 3),
            "unique": int(s.nunique(dropna=True))}
    if pd.api.types.is_bool_dtype(s):
        info["type"] = "boolean"
        info["true"] = int(s.sum())
    elif pd.api.types.is_numeric_dtype(s):
        info["type"] = "numeric"
        info.update(numeric_stats(s))
    else:
        dates = try_dates(s)
        if dates is not None:
            info["type"] = "date"
            info["min"], info["max"] = str(dates.min().date()), str(dates.max().date())
            info["span_days"] = int((dates.max() - dates.min()).days)
        else:
            info["type"] = "text"
            counts = s.dropna().astype(str).value_counts()
            info["top"] = [[str(v), int(c)] for v, c in counts.head(TOP_VALUES).items()]
            info["avg_length"] = num(s.dropna().astype(str).str.len().mean(), 3)
    if non_null and info["unique"] == non_null and info["type"] in ("text", "numeric") and non_null > 10:
        info["id_like"] = True
    if info["unique"] == 1:
        info["constant"] = True
    return info


def correlations(df: pd.DataFrame) -> list:
    numeric = df.select_dtypes("number")
    numeric = numeric.loc[:, numeric.nunique() > 1]
    if numeric.shape[1] < 2:
        return []
    corr = numeric.corr()
    pairs = []
    cols = list(corr.columns)
    for i, a in enumerate(cols):
        for b in cols[i + 1:]:
            r = corr.loc[a, b]
            if not math.isnan(r) and abs(r) >= STRONG_CORRELATION:
                pairs.append([str(a), str(b), num(r, 3)])
    pairs.sort(key=lambda p: -abs(p[2]))
    return pairs[:MAX_CORRELATIONS]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("csv")
    ap.add_argument("--sep")
    ap.add_argument("--out")
    a = ap.parse_args()
    path = resolve(a.csv)
    sep = a.sep or detect_separator(path)
    try:
        df = pd.read_csv(path, sep=sep, nrows=MAX_ROWS + 1, low_memory=False, encoding_errors="replace")
    except (pd.errors.ParserError, pd.errors.EmptyDataError, UnicodeDecodeError) as e:
        fail(f"cannot read the file as CSV with separator {sep!r}: {e}")
    sampled = len(df) > MAX_ROWS
    df = df.head(MAX_ROWS)
    if df.shape[1] < 2 and not a.sep:
        fail(f"only one column found with separator {sep!r}; retry with --sep")
    result = {
        "file": a.csv, "separator": sep, "rows": int(len(df)), "sampled": sampled,
        "columns": int(df.shape[1]), "analyzed_columns": min(int(df.shape[1]), MAX_COLUMNS),
        "duplicate_rows": int(df.duplicated().sum()),
        "columns_detail": [column_profile(c, df[c]) for c in list(df.columns)[:MAX_COLUMNS]],
        "correlations": correlations(df.iloc[:, :MAX_COLUMNS]),
    }
    text = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    if a.out:
        if not LIVE:
            fail("--out needs the live workspace (your key does not mount it); print the JSON and save it with write_file")
        target = os.path.join(LIVE, *[p for p in a.out.split("/") if p not in ("", ".", "..")])
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(text)
        print(json.dumps({"written": a.out, "bytes": len(text.encode())}))
    else:
        print(text)


if __name__ == "__main__":
    main()
