"""Sandbox setup for one run. Started by server.py as root inside fresh namespaces:

    unshare --mount --pid --ipc --uts [--net] --fork --kill-child --mount-proc python3 -I sandbox.py <spec file>

In the new mount namespace it hides everything the script must not see, then drops to an unprivileged user
(without capabilities) and executes the script:
  - /runs  -> empty tmpfs, except the run's own directory
  - /ws    -> empty tmpfs (the whole workspace)
  - /workspace -> the key root, only with the workspace grant; read-only unless writable; excluded names masked
  - /tmp   -> fresh tmpfs
The container root file system is read-only and holds no secrets; /proc only shows the sandbox's own processes.
Setup errors are reported as "SANDBOX-ERROR: …" on stderr with exit code 125.
"""

import ctypes
import json
import os
import resource
import sys

MS_RDONLY, MS_NOSUID, MS_NODEV, MS_REMOUNT, MS_BIND, MS_MOVE, MS_REC = 1, 2, 4, 32, 4096, 8192, 16384
MS_PRIVATE = 1 << 18
SETUP_ERROR = 125
STAGE_RUN, STAGE_WS = "/mnt/run", "/mnt/ws"

_libc = ctypes.CDLL(None, use_errno=True)


def mount(src, target, fstype, flags, data=None):
    enc = lambda s: s.encode() if s is not None else None  # noqa: E731
    if _libc.mount(enc(src), enc(target), enc(fstype), flags, enc(data)) != 0:
        err = ctypes.get_errno()
        raise OSError(err, f"mount {src or fstype} on {target}: {os.strerror(err)}")


def setup(spec):
    mount(None, "/", None, MS_REC | MS_PRIVATE)
    run = spec["run"]
    mount(run, STAGE_RUN, None, MS_BIND)
    if spec.get("ws"):
        mount(spec["ws"], STAGE_WS, None, MS_BIND)
    mount("tmpfs", "/runs", "tmpfs", MS_NOSUID | MS_NODEV, "size=64k,mode=755")
    os.makedirs(run)
    mount(STAGE_RUN, run, None, MS_MOVE)
    mount(None, run, None, MS_REMOUNT | MS_BIND | MS_NOSUID | MS_NODEV)
    mount("tmpfs", "/ws", "tmpfs", MS_NOSUID | MS_NODEV | MS_RDONLY, "size=4k,mode=755")
    if spec.get("ws"):
        mount(STAGE_WS, "/workspace", None, MS_MOVE)
        ro = 0 if spec.get("ws_rw") else MS_RDONLY
        mount(None, "/workspace", None, MS_REMOUNT | MS_BIND | MS_NOSUID | MS_NODEV | ro)
        for path, is_dir in spec.get("masks", []):
            if is_dir:
                mount("tmpfs", path, "tmpfs", MS_RDONLY | MS_NOSUID | MS_NODEV, "size=4k,mode=555")
            else:
                mount("/dev/null", path, None, MS_BIND)
    mount("tmpfs", "/tmp", "tmpfs", MS_NOSUID | MS_NODEV, f"size={int(spec.get('tmp_mb', 128))}m,mode=1777")


def drop_privileges(spec):
    os.setgroups([int(g) for g in spec.get("groups", [])])
    gid, uid = int(spec["gid"]), int(spec["uid"])
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    if os.getuid() == 0 or os.geteuid() == 0 or uid == 0:
        raise OSError("refusing to run scripts as root")


def main():
    try:
        path = sys.argv[1]
        with open(path) as f:
            spec = json.load(f)
        os.unlink(path)
        setup(spec)
        if spec.get("rlimit_as_mb"):
            n = int(spec["rlimit_as_mb"]) * 1024 * 1024
            resource.setrlimit(resource.RLIMIT_AS, (n, n))
        drop_privileges(spec)
        os.umask(0o022)
        os.chdir(spec["cwd"])
    except Exception as e:  # noqa: BLE001
        sys.stderr.write(f"SANDBOX-ERROR: {e}\n")
        sys.exit(SETUP_ERROR)
    os.execve(spec["argv"][0], spec["argv"], spec["env"])


if __name__ == "__main__":
    main()
