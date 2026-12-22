"""Code runner for run_js, run_python and run_skill_script (container "code-runner").

mcp-server prepares a run directory under RUNS_DIR (a copy of the files a script may see) and calls POST /run.
Each run gets its own sandbox (sandbox.py): new mount, PID, IPC and UTS namespaces, an unprivileged user without
capabilities, only its own run directory, and – depending on the key's grants sent by mcp-server –
  - workspace: the key root mounted live at /workspace (read-only or read-write, excluded names masked)
  - network:   "none" (own empty network namespace), "local" (private address ranges), "internet" (public
               addresses) or "all"; the stack itself (own subnets, RUNNER_BLOCK_PORTS) is never reachable.
Network grants are enforced with iptables rules on a marker group the script runs with.

The server itself runs as root in the container (it needs CAP_SYS_ADMIN for the mounts and CAP_NET_ADMIN for the
rules); scripts never do. Script output is returned, never logged.
"""

from __future__ import annotations

import fnmatch
import hmac
import json
import logging
import os
import re
import signal
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("runner")

TOKEN = os.environ.get("RUNNER_TOKEN", "")
RUNS_DIR = os.path.realpath(os.environ.get("RUNS_DIR", "/runs"))
WS_DIR = os.path.realpath(os.environ.get("WS_DIR", "/ws"))
PORT = int(os.environ.get("RUNNER_PORT") or 8790)
MAX_TIMEOUT = int(os.environ.get("RUN_MAX_TIMEOUT") or 120)
MAX_CONCURRENT = int(os.environ.get("RUN_MAX_CONCURRENT") or 2)
MAX_MEMORY_MB = int(os.environ.get("RUN_MAX_MEMORY_MB") or 256)          # Node heap
PY_MAX_MEMORY_MB = int(os.environ.get("RUN_PY_MAX_MEMORY_MB") or 768)    # Python address space
TMP_MB = int(os.environ.get("RUN_TMP_MB") or 128)
THREADS = int(os.environ.get("RUN_THREADS") or 2)                        # = the container's CPU limit
SCRIPT_UID = int(os.environ.get("SCRIPT_UID") or 1000)
SCRIPT_GID = int(os.environ.get("SCRIPT_GID") or 1000)
BLOCK_PORTS = [p.strip() for p in os.environ.get("RUNNER_BLOCK_PORTS", "").split(",") if p.strip().isdigit()]
SANDBOX = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sandbox.py")
NODE = "/usr/local/bin/node"
PYTHON = "/usr/local/bin/python3"

HEAD_CHARS, TAIL_CHARS = 4000, 12000
MAX_MASKS = 5000
RUN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
LANGS = {"js": (".js", ".cjs", ".mjs"), "python": (".py",)}
NETWORKS = ("none", "local", "internet", "all")
NET_GROUPS = {"local": 2001, "internet": 2002, "all": 2003}      # marker groups the iptables rules match on
PRIVATE_V4 = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10")
PRIVATE_V6 = ("fc00::/7", "fe80::/10")
DNS_V4 = "127.0.0.11"     # Docker's embedded DNS server (on loopback)
WORKSPACE = "/workspace"
SETUP_ERROR = 125

state = {"running": 0, "network": False, "network_error": None}
lock = threading.Lock()


# ---------------------------------------------------------------------------- network rules

def own_subnets(family: str = "-4") -> list[str]:
    """Subnets of the container's interfaces (the runner networks = the stack), without loopback."""
    try:
        out = subprocess.run(["ip", "-o", family, "route", "show", "scope", "link"], capture_output=True,
                             text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return []
    nets = {line.split()[0] for line in out.splitlines() if line.split() and "/" in line.split()[0]}
    return sorted(n for n in nets if not n.startswith("fe80:"))


def iptables_rules(subnets: list[str], block_ports: list[str], v6: bool = False) -> list[list[str]]:
    """OUTPUT chain rules (iptables or, with v6, ip6tables argument lists) for the marker groups."""
    private = PRIVATE_V6 if v6 else PRIVATE_V4
    reject = ["-j", "REJECT", "--reject-with", "icmp6-adm-prohibited" if v6 else "icmp-admin-prohibited"]
    rules: list[list[str]] = []
    for name, gid in NET_GROUPS.items():
        own = ["-A", "OUTPUT", "-m", "owner", "--gid-owner", str(gid), "--suppl-groups"]
        if not v6:
            rules.append(own + ["-o", "lo", "-d", DNS_V4, "-j", "ACCEPT"])   # name resolution
        rules.append(own + ["-o", "lo"] + reject)                           # no local services (runner, other runs)
        for net in subnets:                                                 # never the stack's own networks
            rules.append(own + ["-d", net] + reject)
        if block_ports:                                                     # nor its published ports on the host
            for net in private:
                rules.append(own + ["-d", net, "-p", "tcp", "-m", "multiport", "--dports", ",".join(block_ports)]
                             + reject)
        if name == "local":
            for net in private:
                rules.append(own + ["-d", net, "-j", "ACCEPT"])
            rules.append(own + reject)
        elif name == "internet":
            for net in private:
                rules.append(own + ["-d", net] + reject)
            rules.append(own + ["-j", "ACCEPT"])
        else:
            rules.append(own + ["-j", "ACCEPT"])
    return rules


def setup_network() -> None:
    """Install the rules. If IPv4 fails, network grants are refused; if IPv6 fails, IPv6 is switched off for
    the marker groups by refusing the grants as well (fail closed)."""
    try:
        for tool, rules in (("iptables", iptables_rules(own_subnets("-4"), BLOCK_PORTS)),
                            ("ip6tables", iptables_rules(own_subnets("-6"), BLOCK_PORTS, v6=True))):
            for rule in rules:
                subprocess.run([tool, *rule], check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError) as e:
        state["network_error"] = getattr(e, "stderr", None) or str(e)
        log.error("network rules could not be set – runs with network access are refused: %s", state["network_error"])
        return
    state["network"] = True


# ---------------------------------------------------------------------------- requests

def validate(r) -> str | None:
    if not isinstance(r, dict):
        return "body must be an object"
    if not isinstance(r.get("run_id"), str) or not RUN_ID_RE.match(r["run_id"]):
        return "invalid run_id"
    if r.get("lang", "js") not in LANGS:
        return "invalid lang"
    if not isinstance(r.get("script"), str) or not r["script"] or "\0" in r["script"]:
        return "invalid script"
    if r.get("script_base", "run") not in ("run", "workspace"):
        return "invalid script_base"
    args = r.get("args", [])
    if not isinstance(args, list) or len(args) > 50 or not all(
            isinstance(a, str) and len(a) <= 1000 and "\0" not in a for a in args):
        return "invalid args"
    t = r.get("timeout")
    if isinstance(t, bool) or not isinstance(t, (int, float)) or t < 1:
        return "invalid timeout"
    if r.get("network", "none") not in NETWORKS:
        return "invalid network"
    ws = r.get("workspace")
    if ws is not None:
        if not isinstance(ws, dict) or not isinstance(ws.get("subdir", ""), str) \
                or not isinstance(ws.get("writable", False), bool) \
                or not isinstance(ws.get("excludes", []), list) \
                or not all(isinstance(p, str) for p in ws.get("excludes", [])) \
                or not isinstance(ws.get("hide", []), list) \
                or not all(isinstance(p, str) and p and "/" not in p and p not in (".", "..")
                           for p in ws.get("hide", [])):
            return "invalid workspace"
    elif r.get("script_base") == "workspace":
        return "script_base 'workspace' needs workspace"
    return None


def inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + os.sep)


def key_root(subdir: str) -> str:
    parts = [p for p in subdir.replace("\\", "/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("invalid workspace subdir")
    root = os.path.join(WS_DIR, *parts)
    real = os.path.realpath(root)
    if real != root or not os.path.isdir(real):
        raise ValueError("workspace subdir does not exist or is not a plain directory")
    return real


def excluded(name: str, patterns: list[str]) -> bool:
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, p.lower()) for p in patterns)


def find_masks(root: str, patterns: list[str], target: str = WORKSPACE,
               hide: list[str] | None = None) -> list[tuple[str, bool]]:
    """Excluded files and directories below root, as (path inside the sandbox, is_dir). Symlinks are not masked:
    inside the sandbox they can only point to the key root itself or to the container's own files. 'hide' = names
    directly in root that are masked as well (case-insensitive) and not scanned (the server's session
    directories)."""
    masks: list[tuple[str, bool]] = []
    hidden = {h.lower() for h in hide or []}

    def fail(e: OSError) -> None:     # fail closed: an unreadable directory could hide excluded entries
        raise ValueError(f"cannot scan the key root for excluded names: {e.strerror or e}")

    for d, dirs, files in os.walk(root, followlinks=False, onerror=fail):
        rel = os.path.relpath(d, root)
        base = target if rel == "." else os.path.join(target, rel)
        keep = []
        for name in dirs:
            p = os.path.join(d, name)
            if rel == "." and name.lower() in hidden and not os.path.islink(p):
                masks.append((os.path.join(base, name), True))
            elif excluded(name, patterns) and not os.path.islink(p):
                masks.append((os.path.join(base, name), True))
            elif not os.path.islink(p):
                keep.append(name)
        dirs[:] = keep
        for name in files:
            if (excluded(name, patterns) or (rel == "." and name.lower() in hidden)) \
                    and not os.path.islink(os.path.join(d, name)):
                masks.append((os.path.join(base, name), False))
        if len(masks) > MAX_MASKS:
            raise ValueError(f"too many excluded entries in the key root (more than {MAX_MASKS})")
    return masks


def build_spec(r: dict, run_dir: str) -> dict:
    lang = r.get("lang", "js")
    ws = r.get("workspace")
    root = key_root(ws.get("subdir", "")) if ws else None
    if r.get("script_base") == "workspace":
        script = os.path.realpath(os.path.join(root, r["script"]))
        if not inside(script, root) or not os.path.isfile(script):
            raise ValueError("script must be a file inside the key root")
        if any(excluded(part, ws.get("excludes", [])) for part in os.path.relpath(script, root).split(os.sep)):
            raise ValueError("script must be a file inside the key root")
        sandbox_script = os.path.join(WORKSPACE, os.path.relpath(script, root))
    else:
        script = os.path.realpath(os.path.join(run_dir, r["script"]))
        if not inside(script, run_dir) or not os.path.isfile(script):
            raise ValueError("script must be a file inside the run directory")
        sandbox_script = script
    if not sandbox_script.lower().endswith(LANGS[lang]):
        raise ValueError(f"a {lang} script must end with {', '.join(LANGS[lang])}")
    writable = bool(ws and ws.get("writable"))
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/tmp", "TMPDIR": "/tmp", "LANG": "C.UTF-8",
           "CI": "1", "NO_COLOR": "1", "MCP_RUN_DIR": run_dir}
    if ws:
        env["MCP_WORKSPACE"] = WORKSPACE
    if lang == "js":
        argv = [NODE, "--permission", f"--allow-fs-read={run_dir}", f"--allow-fs-write={run_dir}",
                "--allow-fs-read=/tmp", "--allow-fs-write=/tmp"]
        if ws:
            argv.append(f"--allow-fs-read={WORKSPACE}")
            if writable:
                argv.append(f"--allow-fs-write={WORKSPACE}")
        argv += [f"--max-old-space-size={MAX_MEMORY_MB}", sandbox_script]
        env["NODE_ENV"] = "test"
        rlimit = None
    else:
        argv = [PYTHON, "-s", "-B", "-u", sandbox_script]
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        # numeric libraries size their thread pools (and memory buffers) by the host's CPUs, which breaks under
        # the address-space limit; the container has at most RUN_THREADS CPUs anyway
        for var in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_MAX_THREADS"):
            env[var] = str(THREADS)
        rlimit = PY_MAX_MEMORY_MB
    network = r.get("network", "none")
    return {
        "run": run_dir, "ws": root, "ws_rw": writable,
        "masks": find_masks(root, ws.get("excludes", []), hide=ws.get("hide", [])) if ws else [],
        "uid": SCRIPT_UID, "gid": SCRIPT_GID,
        "groups": [NET_GROUPS[network]] if network in NET_GROUPS else [],
        "cwd": os.path.dirname(sandbox_script), "argv": argv + list(r.get("args") or []), "env": env,
        "rlimit_as_mb": rlimit, "tmp_mb": TMP_MB,
    }


class Collector:
    """Keeps the first HEAD_CHARS and the last TAIL_CHARS of a stream."""

    def __init__(self):
        self.head, self.tail, self.total = "", "", 0

    def add(self, s: str) -> None:
        self.total += len(s)
        if len(self.head) < HEAD_CHARS:
            n = HEAD_CHARS - len(self.head)
            self.head += s[:n]
            s = s[n:]
        if s:
            self.tail = (self.tail + s)[-TAIL_CHARS:]

    def result(self) -> tuple[str, bool]:
        omitted = self.total - len(self.head) - len(self.tail)
        if omitted > 0:
            return f"{self.head}\n…[{omitted} characters omitted]…\n{self.tail}", True
        return self.head + self.tail, False


def _pump(stream, col: Collector) -> None:
    import codecs
    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
    for chunk in iter(lambda: stream.read1(65536), b""):
        col.add(dec.decode(chunk))
    col.add(dec.decode(b"", final=True))


def runtime_version(lang: str) -> str:
    if lang == "js":
        return "node " + subprocess.run([NODE, "--version"], capture_output=True, text=True).stdout.strip()
    return "python " + ".".join(map(str, sys.version_info[:3]))


VERSIONS: dict[str, str] = {}


def execute(r: dict) -> tuple[int, dict]:
    run_dir = os.path.realpath(os.path.join(RUNS_DIR, r["run_id"]))
    if not inside(run_dir, RUNS_DIR) or not os.path.isdir(run_dir):
        return 400, {"error": "run directory not found"}
    network = r.get("network", "none")
    if network != "none" and not state["network"]:
        return 503, {"error": "network access is not available in the runner (network rules could not be set)"}
    try:
        spec = build_spec(r, run_dir)
    except (ValueError, OSError) as e:
        return 400, {"error": str(e)}
    spec_path = f"/tmp/spec-{r['run_id']}.json"
    fd = os.open(spec_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(spec, f)
    cmd = ["unshare", "--mount", "--pid", "--ipc", "--uts", "--fork", "--kill-child", "--mount-proc"]
    if network == "none":
        cmd.append("--net")
    cmd += [PYTHON, "-I", SANDBOX, spec_path]
    secs = min(float(r["timeout"]), MAX_TIMEOUT)
    t0 = time.monotonic()
    out, err = Collector(), Collector()
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True, env={"PATH": "/usr/local/bin:/usr/bin:/bin"})
    except OSError as e:
        return 500, {"error": f"could not start the sandbox: {e}"}
    pumps = [threading.Thread(target=_pump, args=(proc.stdout, out), daemon=True),
             threading.Thread(target=_pump, args=(proc.stderr, err), daemon=True)]
    for t in pumps:
        t.start()
    timed_out = False
    try:
        proc.wait(timeout=secs)
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            # the whole group: unshare and the sandbox's init (needs CAP_KILL, the script runs as another user);
            # when the sandbox's init dies, the kernel kills everything else in its PID namespace
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()
    for t in pumps:
        t.join(5)
    proc.stdout.close()
    proc.stderr.close()
    try:
        os.unlink(spec_path)
    except FileNotFoundError:
        pass
    o, o_trunc = out.result()
    e, e_trunc = err.result()
    if proc.returncode == SETUP_ERROR and e.startswith("SANDBOX-ERROR:"):
        log.error("sandbox setup failed: %s", e.strip())
        return 500, {"error": "sandbox setup failed: " + e.strip()[len("SANDBOX-ERROR:"):].strip()}
    code = proc.returncode
    lang = r.get("lang", "js")
    if lang not in VERSIONS:
        VERSIONS[lang] = runtime_version(lang)
    result = {
        "exit_code": code if code is not None and code >= 0 else None,
        "signal": signal.Signals(-code).name if code is not None and code < 0 else ("SIGKILL" if timed_out else None),
        "timed_out": timed_out, "duration_ms": round((time.monotonic() - t0) * 1000),
        "stdout": o, "stderr": e, "stdout_truncated": o_trunc, "stderr_truncated": e_trunc,
        "runtime": VERSIONS[lang], "network": network, "workspace": bool(spec["ws"]),
    }
    if lang == "js":
        result["node"] = VERSIONS[lang].split(" ", 1)[1]
    return 200, result


class Handler(BaseHTTPRequestHandler):
    server_version = "code-runner"

    def log_message(self, fmt, *args):  # no request logging (paths only, but keep it quiet)
        pass

    def send(self, status: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            return self.send(200, {"status": "ok", "running": state["running"], "network": state["network"]})
        self.send(404, {"error": "not found"})

    def do_POST(self):
        if self.path != "/run":
            return self.send(404, {"error": "not found"})
        given = (self.headers.get("Authorization") or "").removeprefix("Bearer ").encode()
        if not hmac.compare_digest(given, TOKEN.encode()):
            return self.send(401, {"error": "unauthorized"})
        length = int(self.headers.get("Content-Length") or 0)
        if length > 65536:
            return self.send(413, {"error": "body too large"})
        try:
            r = json.loads(self.rfile.read(length) or b"null")
        except ValueError:
            return self.send(400, {"error": "invalid JSON"})
        problem = validate(r)
        if problem:
            return self.send(400, {"error": problem})
        with lock:
            if state["running"] >= MAX_CONCURRENT:
                return self.send(429, {"error": f"runner busy (max {MAX_CONCURRENT} runs at a time)"})
            state["running"] += 1
        try:
            status, data = execute(r)
        except Exception:  # noqa: BLE001
            log.exception("internal error")
            status, data = 500, {"error": "internal error"}
        finally:
            with lock:
                state["running"] -= 1
        self.send(status, data)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)
    if len(TOKEN) < 16:
        # stay idle instead of exiting, so Docker does not restart it in a loop; the code tools stay unavailable
        log.error("RUNNER_TOKEN is missing or shorter than 16 characters – the code runner is disabled")
        while True:
            time.sleep(1 << 20)
    if os.geteuid() != 0:
        log.warning("not running as root: sandboxes cannot be created")
    setup_network()
    log.info("code-runner on :%d (runs in %s, workspace %s, network rules %s)", PORT, RUNS_DIR, WS_DIR,
             "on" if state["network"] else "off")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
