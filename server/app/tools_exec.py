"""Code tools: run_js runs a JavaScript file in the isolated runner container (runner/).

For each run, the files under 'root' are copied into a fresh run directory (RUNS_DIR/<run id>) – through the
Resolver, so excluded names (.env, .git, …), symlinks and paths outside the key root never get there. The runner
only sees that copy; it executes the script with Node's permission model and without internet access, and the
copy is deleted afterwards, so whatever the script writes is discarded. Script output is returned to the caller
but never logged.
"""

from __future__ import annotations

import os
import secrets
import shutil
from pathlib import Path

import httpx

from .keys import KeyContext
from .paths import Denied, Invalid, NotFound, Resolver, ToolError
from .tools_fs import Result

SCRIPT_SUFFIXES = (".js", ".cjs", ".mjs")


def _copy_tree(kc: KeyContext, res: Resolver, base: Path, dest: Path) -> tuple[int, int]:
    """Copy the visible files below base into dest. Returns (files, bytes); refuses roots over the limits."""
    s = kc.settings
    files = size = 0

    def walk(d: Path, out: Path) -> None:
        nonlocal files, size
        for name in sorted(os.listdir(d)):
            if not res.visible(name):
                continue
            try:
                p = res.resolve(res.rel(d / name))     # exclude and symlink rules of the key
            except (Denied, NotFound):
                continue
            if p.is_dir():
                (out / name).mkdir()
                walk(p, out / name)
            elif p.is_file():
                files += 1
                size += p.stat().st_size
                if files > s.run_max_files or size > s.run_max_bytes:
                    raise Invalid(f"'root' is too large to run (limit {s.run_max_files} files / {s.run_max_bytes} "
                                  "bytes); choose a smaller directory, e.g. the project directory")
                shutil.copyfile(p, out / name)

    walk(base, dest)
    return files, size


def run_js(kc: KeyContext, res: Resolver, path: str, root: str | None = None, args: list[str] | None = None,
           timeout: int | None = None) -> Result:
    s = kc.settings
    if not s.runner_enabled:
        raise ToolError("running code is not available: no runner is configured")
    script = res.resolve(path)
    if not script.is_file():
        raise NotFound(f"not found: {path}")
    if script.suffix.lower() not in SCRIPT_SUFFIXES:
        raise Invalid(f"only {', '.join(SCRIPT_SUFFIXES)} files can be run")
    base = res.resolve(root) if root not in (None, "") else script.parent
    if not base.is_dir():
        raise NotFound(f"root is not a directory: {root}")
    if base not in script.parents:
        raise Invalid("the script must be inside 'root'")
    secs = max(1, min(int(timeout or s.run_timeout), s.run_max_timeout))

    run_id = secrets.token_hex(12)
    run_dir = s.runs_dir / run_id
    try:
        run_dir.mkdir(parents=True)
        files, size = _copy_tree(kc, res, base, run_dir)
        try:
            resp = httpx.post(f"{s.runner_url}/run", timeout=secs + 15,
                              headers={"Authorization": f"Bearer {s.runner_token}"},
                              json={"run_id": run_id, "script": script.relative_to(base).as_posix(),
                                    "args": list(args or []), "timeout": secs})
        except httpx.HTTPError as e:
            raise ToolError(f"the code runner is not reachable: {type(e).__name__}")
        try:
            data = resp.json()
        except ValueError:
            data = {}
        if resp.status_code == 429:
            raise ToolError(data.get("error") or "the code runner is busy; try again")
        if resp.status_code != 200:
            raise ToolError(f"the code runner failed: {data.get('error') or f'HTTP {resp.status_code}'}")
    finally:
        shutil.rmtree(run_dir, ignore_errors=True)

    out = {
        "path": res.rel(script), "root": res.rel(base), "files_copied": files,
        "exit_code": data.get("exit_code"), "timed_out": bool(data.get("timed_out")), "signal": data.get("signal"),
        "duration_ms": data.get("duration_ms"), "node": data.get("node"),
        "stdout": data.get("stdout", ""), "stderr": data.get("stderr", ""),
    }
    if data.get("stdout_truncated") or data.get("stderr_truncated"):
        out["output_truncated"] = True
    if out["timed_out"]:
        out["note"] = f"stopped after the timeout of {secs} s"
    return Result(out, nbytes=len(out["stdout"]) + len(out["stderr"]))
