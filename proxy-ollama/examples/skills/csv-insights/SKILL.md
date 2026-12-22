---
name: csv-insights
description: Profile a CSV file and write a Markdown report (columns and types, missing values, numeric statistics, outliers, top categories, date ranges, strong correlations). Use when asked to analyze, profile, summarize, check the quality of or report on a CSV file or other tabular data.
allowed-tools: list_dir, file_info, read_file, write_file
---
# CSV insights

Two scripts do the work: `scripts/analyze.py` (Python, pandas) computes the statistics as compact JSON, and
`scripts/render.js` (Node.js) turns that JSON into a Markdown report. You then add a short interpretation.

## Workflow

1. **Find the file.** Use `list_dir`/`file_info` to confirm the CSV path (relative to the workspace root) and its
   size. Files over 50 MB: tell the user that the analysis may hit the time or memory limit and ask before running.

2. **Analyze** with `run_skill_script`:
   - `name`: `csv-insights`, `path`: `scripts/analyze.py`
   - `args`: `["<csv path>"]` – optional extra args: `--sep ";"` (separator, default: detected),
     `--out <path>` (only if the result says `"workspace": "/workspace"`, see step 3)
   - `workspace_root`: the folder that contains the CSV (e.g. `data` for `data/sales.csv`; `.` for the root)

   The result's `stdout` is one JSON object. If `exit_code` is not 0, read `stderr`, explain the problem
   (e.g. not a CSV, wrong separator) and stop or retry once with `--sep`.

3. **Save the statistics** next to the CSV as `<name>.stats.json` (e.g. `data/sales.stats.json`):
   - normally: `write_file` with exactly the `stdout` of step 2 (do not change or reformat it);
   - if the result of step 2 contains `"workspace": "/workspace"`, your key mounts the workspace live: run step 2
     again with `--out <stats path>` instead of copying the JSON yourself.
   - If you cannot write files (read-only key), skip steps 3–5 and summarize the JSON in your answer instead.

4. **Render** with `run_skill_script`: `path`: `scripts/render.js`, `args`: `["<stats path>"]` (optionally
   `--out <report path>` in live mode), `workspace_root`: the same folder as in step 2. `stdout` is the report.

5. **Save the report** as `<name>.report.md` next to the CSV with `write_file` (or `--out` in live mode).

6. **Answer** with the report path and 3–5 key findings in plain language. Read `reference/interpretation.md` for
   how to judge the numbers (which missing-value rates, skew, outliers or correlations are worth mentioning) –
   only if the report contains findings you are unsure about.

## Notes

- Never invent numbers: every figure in your answer must come from the JSON or the report.
- The analysis uses the first 200 000 rows; the JSON says so in `"sampled"` if the file is larger.
- `examples/sales.csv` in this skill folder is a small test file: run step 2 with `args: ["examples/sales.csv"]`
  and no `workspace_root` to try the scripts without workspace data (save results to the workspace, not the skill).
