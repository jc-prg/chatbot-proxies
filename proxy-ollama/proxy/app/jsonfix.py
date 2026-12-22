"""JSON detection and repair of model output (ported from proxy-claude/http_proxy.py) and the response format."""

from __future__ import annotations

import ast
import json
import re
from typing import Optional

_FENCE_RE = re.compile(r"```[ \t]*(?:json|JSON|javascript|js)?[ \t]*\r?\n?(.*?)```", re.DOTALL)
_SMART_QUOTES = str.maketrans({"“": '"', "”": '"', "„": '"', "«": '"', "»": '"',
                               "‘": "'", "’": "'", "‚": "'"})
INFO_KEY = "information"


def _loads_container(s: str):
    """json.loads, but only an object/array counts as a match."""
    try:
        v = json.loads(s)
    except (json.JSONDecodeError, ValueError):
        return None
    return v if isinstance(v, (dict, list)) else None


def _balanced_segments(text: str):
    """Yields all balanced {...}/[...] segments (string-aware), longest first per start position."""
    pairs = {"{": "}", "[": "]"}
    i, n = 0, len(text)
    while i < n:
        if text[i] in pairs:
            stack, quote, esc = [], None, False
            for j in range(i, n):
                c = text[j]
                if quote:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == quote:
                        quote = None
                    continue
                if c in ('"', "'"):
                    quote = c
                elif c in pairs:
                    stack.append(pairs[c])
                elif c in "}]":
                    if not stack or stack.pop() != c:
                        break
                    if not stack:
                        yield text[i:j + 1]
                        i = j  # continue after this segment
                        break
        i += 1


def _strip_comments(s: str) -> str:
    out, quote, esc, i = [], None, False, 0
    while i < len(s):
        c = s[i]
        if quote:
            out.append(c)
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == quote:
                quote = None
            i += 1
            continue
        if c in ('"', "'"):
            quote = c
        elif s.startswith("//", i):
            end = s.find("\n", i)
            i = len(s) if end < 0 else end
            continue
        elif s.startswith("/*", i):
            end = s.find("*/", i + 2)
            i = len(s) if end < 0 else end + 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _repair(s: str):
    s = s.lstrip("﻿").translate(_SMART_QUOTES)
    s = _strip_comments(s)
    s = re.sub(r",\s*([}\]])", r"\1", s)                                   # trailing commas
    s = re.sub(r'([{,]\s*)([A-Za-z_][A-Za-z0-9_\-]*)(\s*:)', r'\1"\2"\3', s)  # unquoted keys
    v = _loads_container(s)
    if v is not None:
        return v
    s2 = re.sub(r"\bTrue\b", "true", re.sub(r"\bFalse\b", "false", re.sub(r"\bNone\b", "null", s)))
    v = _loads_container(s2)
    if v is not None:
        return v
    # Python literal (single quotes etc.)
    s3 = re.sub(r"\btrue\b", "True", re.sub(r"\bfalse\b", "False", re.sub(r"\bnull\b", "None", s)))
    try:
        v = ast.literal_eval(s3)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    if isinstance(v, (dict, list)):
        try:
            return json.loads(json.dumps(v))  # make sure it is JSON-serializable
        except (TypeError, ValueError):
            return None
    return None


def extract_json(text: str):
    """(True, obj|list) if the text is or contains JSON (repaired if needed), else (False, None)."""
    t = (text or "").strip().lstrip("﻿")
    if not t:
        return False, None
    candidates = [t]
    candidates += [m.group(1).strip() for m in _FENCE_RE.finditer(t)]
    for c in candidates:
        v = _loads_container(c)
        if v is not None:
            return True, v
    segments = []
    for c in candidates:
        segments += list(_balanced_segments(c))
    segments.sort(key=len, reverse=True)
    for seg in segments:
        v = _loads_container(seg)
        if v is not None:
            return True, v
    for c in candidates + segments:
        v = _repair(c)
        if v is not None:
            return True, v
    return False, None


def format_answer(text: str, information: Optional[dict] = None):
    """JSON object → returned with "information" added (if the model used that key itself: "_information");
    JSON array → {"data": [...]}; anything else → {"answer": text}."""
    ok, value = extract_json(text)
    if not ok:
        value = {"answer": text}
    elif isinstance(value, list):
        value = {"data": value}
    if information is not None:
        value["_" + INFO_KEY if INFO_KEY in value else INFO_KEY] = information
    return value
