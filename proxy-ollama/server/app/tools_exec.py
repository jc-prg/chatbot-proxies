"""Code tools: run_js / run_python run a script in the code runner container (runner/), each run in its own sandbox.

Default: the files under 'root' are copied into a fresh run directory (RUNS_DIR/<run id>) – through the Resolver,
so excluded names (.env, .git, …), symlinks and paths outside the key root never get there. The sandbox only sees
that copy and has no network; the copy is deleted afterwards, so whatever the script writes is discarded.
Key grants (rights run_workspace, run_local_network, run_internet) change that: with run_workspace the key root is
mounted live at /workspace (read-write only in read_write mode, excluded names masked by the runner) and workspace
scripts run there directly. Script output is returned to the caller but never logged.
"""

from __future__ import annotations

import os
import secrets
import shutil
from pathlib import Path
from typing import Callable

import httpx

from . import sessions
from .keys import KeyContext
from .paths import RESERVED_TOP, Denied, Invalid, NotFound, Resolver, ToolError
from .tools_fs import Result

LANGUAGES = {"js": (".js", ".cjs", ".mjs"), "python": (".py",)}
SCRIPT_SUFFIXES = LANGUAGES["js"] + LANGUAGES["python"]


def copy_tree(kc: KeyContext, res: Resolver, base: Path, dest: Path) -> tuple[int, int]:
    """Copy the visible files below base into dest. Returns (files, bytes); refuses roots over the limits."""
    s = kc.settings
    files = size = 0

    def walk(d: Path, out: Path) -> None:
        nonlocal files, size
        for name in sorted(os.listdir(d)):
            if not res.visible(name, d):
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



def timeout_seconds(kc: KeyContext, timeout: int | None) -> int:
    s = kc.settings
    return max(1, min(int(timeout or s.run_timeout), s.run_max_timeout))


def language(path: Path | str) -> str:
    suffix = Path(str(path)).suffix.lower()
    for lang, suffixes in LANGUAGES.items():
        if suffix in suffixes:
            return lang
    raise Invalid(f"only {', '.join(s for ss in LANGUAGES.values() for s in ss)} files can be run")


def network_grant(kc: KeyContext) -> str:
    local, internet = bool(kc.rights.get("run_local_network")), bool(kc.rights.get("run_internet"))
    return "all" if local and internet else "local" if local else "internet" if internet else "none"


def workspace_grant(kc: KeyContext) -> dict | None:
    """The key root (in session mode: the session's files directory) for a live mount in the sandbox, or None.
    Read-write only for keys in read_write mode. 'hide' = top-level names the runner masks as well (the session
    directories, when the mount is the workspace root)."""
    if not kc.rights.get("run_workspace"):
        return None
    if kc.session_id:
        sub = sessions.subdir(kc.session_id)
    elif kc.directory_allowed:
        sub = kc.rights.get("subdir", "") or ""
    else:
        return None
    grant = {"subdir": sub, "writable": kc.can_write, "excludes": kc.excludes}
    if sub == "":
        grant["hide"] = list(RESERVED_TOP)
    return grant


def grants_note(kc: KeyContext) -> str:
    """One sentence for the code tool descriptions: what scripts of this key may access."""
    ws = workspace_grant(kc)
    net = {"none": "no network access", "local": "access to the local network only (private addresses)",
           "internet": "internet access (public addresses only)",
           "all": "access to the local network and the internet"}[network_grant(kc)]
    if ws:
        mode = "read-write" if ws["writable"] else "read-only"
        where = (f"The workspace (your key root, in session mode the session directory) is mounted live and {mode} at /workspace inside the sandbox "
                 "(environment variable MCP_WORKSPACE); workspace scripts run there directly, not on a copy")
    else:
        where = "Scripts see only their copied files"
    return f" For your access key: {where}; scripts have {net}."


def execute(kc: KeyContext, prepare: Callable[[Path], int], script: str, args: list[str] | None,
            secs: int, lang: str = "js", script_base: str = "run") -> tuple[dict, int]:
    """Create a run directory, fill it with prepare(run_dir) (returns the number of files copied), run 'script'
    (relative to the run directory, or with script_base 'workspace' to the key root) in the runner with the
    key's grants and remove the directory. Returns (runner reply, files)."""
    s = kc.settings
    if not s.runner_enabled:
        raise ToolError("running code is not available: no runner is configured")
    run_id = secrets.token_hex(12)
    run_dir = s.runs_dir / run_id
    try:
        run_dir.mkdir(parents=True)
        files = prepare(run_dir)
        try:
            resp = httpx.post(f"{s.runner_url}/run", timeout=secs + 15,
                              headers={"Authorization": f"Bearer {s.runner_token}"},
                              json={"run_id": run_id, "lang": lang, "script": script, "script_base": script_base,
                                    "args": list(args or []), "timeout": secs,
                                    "workspace": workspace_grant(kc), "network": network_grant(kc)})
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
    return data, files


def run_result(data: dict, secs: int, **head) -> Result:
    out = {
        **head,
        "exit_code": data.get("exit_code"), "timed_out": bool(data.get("timed_out")), "signal": data.get("signal"),
        "duration_ms": data.get("duration_ms"), "runtime": data.get("runtime") or data.get("node"),
        "stdout": data.get("stdout", ""), "stderr": data.get("stderr", ""),
    }
    if data.get("stdout_truncated") or data.get("stderr_truncated"):
        out["output_truncated"] = True
    if out["timed_out"]:
        out["note"] = f"stopped after the timeout of {secs} s"
    return Result(out, nbytes=len(out["stdout"]) + len(out["stderr"]))


def _run(kc: KeyContext, res: Resolver, lang: str, path: str, root: str | None, args: list[str] | None,
         timeout: int | None) -> Result:
    if not kc.settings.runner_enabled:
        raise ToolError("running code is not available: no runner is configured")
    script = res.resolve(path)
    if not script.is_file():
        raise NotFound(f"not found: {path}")
    if script.suffix.lower() not in LANGUAGES[lang]:
        raise Invalid(f"only {', '.join(LANGUAGES[lang])} files can be run with this tool")
    secs = timeout_seconds(kc, timeout)
    if workspace_grant(kc):
        # live: the script runs in the key root mounted at /workspace; nothing is copied
        data, files = execute(kc, lambda run_dir: 0, res.rel(script), args, secs, lang, "workspace")
        out = run_result(data, secs, path=res.rel(script), workspace="/workspace", files_copied=0)
        if root not in (None, ""):
            out.data["note_root"] = "'root' is ignored: your key runs scripts live in the workspace"
        return out
    base = res.resolve(root) if root not in (None, "") else script.parent
    if not base.is_dir():
        raise NotFound(f"root is not a directory: {root}")
    if base not in script.parents:
        raise Invalid("the script must be inside 'root'")
    data, files = execute(kc, lambda run_dir: copy_tree(kc, res, base, run_dir)[0],
                          script.relative_to(base).as_posix(), args, secs, lang)
    return run_result(data, secs, path=res.rel(script), root=res.rel(base), files_copied=files)


def run_js(kc: KeyContext, res: Resolver, path: str, root: str | None = None, args: list[str] | None = None,
           timeout: int | None = None) -> Result:
    return _run(kc, res, "js", path, root, args, timeout)


def run_python(kc: KeyContext, res: Resolver, path: str, root: str | None = None, args: list[str] | None = None,
               timeout: int | None = None) -> Result:
    return _run(kc, res, "python", path, root, args, timeout)
