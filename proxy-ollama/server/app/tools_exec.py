"""Code tools: run_js / run_python run a script in the code runner container (runner/), each run in its own sandbox.

Default: the files under 'root' are copied into a fresh run directory (RUNS_DIR/<run id>) – through the Resolver,
so excluded names (.env, .git, …), symlinks and paths outside the key root never get there. The sandbox only sees
that copy and has no network; the copy is deleted afterwards, so whatever the script writes is discarded.
Key grants (rights run_workspace, run_local_network, run_internet) change that: with run_workspace the key root is
mounted live at /workspace (read-write only in read_write mode, excluded names masked by the runner) and workspace
scripts run there directly. The read-only context files of a custom key folder (CLAUDE.md, WORKSPACE.md) are
restored after a run with a writable live mount if a script changed, created or removed them.
Script output is returned to the caller but never logged.
"""

from __future__ import annotations

import os
import secrets
import shutil
from pathlib import Path
from typing import Callable

import httpx

from . import folders, sessions
from .keys import KeyContext
from .paths import Denied, Invalid, NotFound, Resolver, ToolError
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
    """The tool root (workspace, in session mode the session's files directory) for a live mount in the sandbox,
    or None. Read-write only for keys in read_write mode. A custom key folder masks every dot entry ('.*')."""
    if not kc.rights.get("run_workspace"):
        return None
    if kc.in_session_folder:
        return {"subdir": sessions.subdir(kc.session_folder or kc.folder, kc.session_id), "writable": kc.can_write,
                "excludes": kc.excludes}
    if kc.directory_allowed and kc.folder:
        return {"subdir": folders.workspace_subdir(kc), "writable": kc.can_write,
                "excludes": folders.workspace_excludes(kc)}
    return None


PROTECTED_SNAPSHOT_MAX = 10_000_000


def _protected_snapshot(kc: KeyContext, grant: dict | None) -> dict[Path, bytes | None] | None:
    """Contents of the read-only context files before a run with a writable live mount (None = nothing to keep)."""
    names = folders.protected_names(kc)
    if not grant or not grant.get("writable") or kc.in_session_folder or not names:
        return None
    base = folders.key_dir(kc.settings, kc.folder)
    snap: dict[Path, bytes | None] = {}
    for name in names:
        p = base / name
        if p.is_file() and not p.is_symlink():
            if p.stat().st_size > PROTECTED_SNAPSHOT_MAX:
                raise ToolError(f"{name} is too large to protect during a live run")
            snap[p] = p.read_bytes()
        else:
            snap[p] = None if not os.path.lexists(p) else b""   # b"" + not a file: leave it alone
    return snap


def _protected_restore(snap: dict[Path, bytes | None] | None) -> list[str]:
    """Undo changes of a script to the read-only context files. Returns the names restored."""
    restored = []
    for p, before in (snap or {}).items():
        try:
            if before is None:
                if p.is_symlink() or p.is_file():
                    p.unlink()
                    restored.append(p.name)
                elif p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                    restored.append(p.name)
            elif before == b"" and not (p.is_file() and not p.is_symlink()):
                continue
            elif p.is_symlink() or not p.is_file() or p.read_bytes() != before:
                if p.is_symlink() or p.is_file():
                    p.unlink()
                elif p.is_dir():
                    shutil.rmtree(p, ignore_errors=True)
                tmp = p.with_name(f".mcp-tmp-{secrets.token_hex(6)}")
                tmp.write_bytes(before)
                os.replace(tmp, p)
                restored.append(p.name)
        except OSError:
            restored.append(p.name + " (failed)")
    return restored


def grants_note(kc: KeyContext) -> str:
    """One sentence for the code tool descriptions: what scripts of this key may access."""
    ws = workspace_grant(kc)
    net = {"none": "no network access", "local": "access to the local network only (private addresses)",
           "internet": "internet access (public addresses only)",
           "all": "access to the local network and the internet"}[network_grant(kc)]
    if ws:
        mode = "read-write" if ws["writable"] else "read-only"
        where = (f"The workspace (in session mode the session directory) is mounted live and {mode} at /workspace inside the sandbox "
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
    grant = workspace_grant(kc)
    snap = None
    restored: list[str] = []
    try:
        run_dir.mkdir(parents=True)
        files = prepare(run_dir)
        snap = _protected_snapshot(kc, grant)
        try:
            resp = httpx.post(f"{s.runner_url}/run", timeout=secs + 15,
                              headers={"Authorization": f"Bearer {s.runner_token}"},
                              json={"run_id": run_id, "lang": lang, "script": script, "script_base": script_base,
                                    "args": list(args or []), "timeout": secs,
                                    "workspace": grant, "network": network_grant(kc)})
        except httpx.HTTPError as e:
            raise ToolError(f"the code runner is not reachable: {type(e).__name__}")
        finally:
            restored = _protected_restore(snap)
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
    if restored:
        data = {**data, "note_protected": f"restored read-only file(s) the script changed: {', '.join(restored)}"}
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
    if data.get("note_protected"):
        out["note_protected"] = data["note_protected"]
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
