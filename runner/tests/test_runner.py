"""Runner tests (stdlib unittest). Run inside the container, which has the capabilities the sandbox needs:

    docker compose run --rm --no-deps code-runner python3 -m unittest discover -s tests -v

The integration tests (real sandboxes) are skipped when not running as root.
"""

import os
import shutil
import sys
import tempfile
import unittest
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import server  # noqa: E402

AS_ROOT = os.geteuid() == 0


def request(**kw):
    r = {"run_id": "run_" + uuid.uuid4().hex[:12], "lang": "python", "script": "t.py", "args": [], "timeout": 20}
    r.update(kw)
    return r


class PureTests(unittest.TestCase):
    def test_validate(self):
        self.assertIsNone(server.validate(request()))
        self.assertEqual(server.validate(request(run_id="../x")), "invalid run_id")
        self.assertEqual(server.validate(request(lang="ruby")), "invalid lang")
        self.assertEqual(server.validate(request(network="lan")), "invalid network")
        self.assertEqual(server.validate(request(timeout=True)), "invalid timeout")
        self.assertEqual(server.validate(request(args=["a\0"])), "invalid args")
        self.assertEqual(server.validate(request(script_base="workspace")), "script_base 'workspace' needs workspace")
        self.assertEqual(server.validate(request(workspace={"excludes": "x"})), "invalid workspace")

    def test_collector(self):
        c = server.Collector()
        c.add("a" * (server.HEAD_CHARS + server.TAIL_CHARS + 10))
        text, truncated = c.result()
        self.assertTrue(truncated)
        self.assertIn("[10 characters omitted]", text)

    def test_find_masks(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f"{d}/a/.git/objects")
            open(f"{d}/a/.env", "w").close()
            open(f"{d}/a/ok.txt", "w").close()
            os.symlink(f"{d}/a/ok.txt", f"{d}/.ENV")
            masks = server.find_masks(d, [".env", ".git"])
            self.assertEqual(sorted(masks), [("/workspace/a/.env", False), ("/workspace/a/.git", True)])

    def test_find_masks_hide_top_level_only(self):
        with tempfile.TemporaryDirectory() as d:
            os.makedirs(f"{d}/sessions/20261218-120000-abcdefghij/files")
            open(f"{d}/sessions/20261218-120000-abcdefghij/files/.env", "w").close()
            os.makedirs(f"{d}/a/sessions")
            masks = server.find_masks(d, [".env"], hide=["sessions"])
            # masked as a whole and not scanned; a nested folder of the same name stays visible
            self.assertEqual(masks, [("/workspace/sessions", True)])

    def test_validate_hide(self):
        base = {"run_id": "a" * 24, "lang": "js", "script": "x.js", "timeout": 5}
        ok = {**base, "workspace": {"subdir": "", "writable": False, "excludes": [], "hide": ["sessions"]}}
        bad = {**base, "workspace": {"subdir": "", "writable": False, "excludes": [], "hide": ["../x"]}}
        self.assertIsNone(server.validate(ok))
        self.assertEqual(server.validate(bad), "invalid workspace")

    def test_iptables_rules(self):
        v4 = server.iptables_rules(["172.30.0.0/16"], ["8765"])
        v6 = server.iptables_rules([], ["8765"], v6=True)
        local = [r for r in v4 if "2001" in r]
        internet = [r for r in v4 if "2002" in r]
        # every profile rejects the stack's subnet and its ports before anything is accepted
        for rules in (local, internet):
            first_accept = next(i for i, r in enumerate(rules) if r[-1] == "ACCEPT" and "lo" not in r)
            self.assertTrue(any("172.30.0.0/16" in r for r in rules[:first_accept]))
            self.assertTrue(any("8765" in r for r in rules[:first_accept]))
        self.assertEqual(local[-1][-4:-2], ["-j", "REJECT"])
        self.assertEqual(internet[-1][-2:], ["-j", "ACCEPT"])
        self.assertTrue(any("fc00::/7" in r and r[-1] == "ACCEPT" and "2001" in r for r in v6))
        self.assertFalse(any("127.0.0.11" in r for r in v6))


@unittest.skipUnless(AS_ROOT, "integration tests need the code-runner container (root with capabilities)")
class SandboxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        server.setup_network()

    def setUp(self):
        self.base = os.path.join(server.RUNS_DIR, "test-" + uuid.uuid4().hex[:8])
        self.ws = os.path.join(self.base, "ws")
        os.makedirs(os.path.join(self.ws, "proj", ".git"))
        with open(os.path.join(self.ws, "proj", ".env"), "w") as f:
            f.write("SECRET=1\n")
        with open(os.path.join(self.ws, "proj", "data.txt"), "w") as f:
            f.write("data\n")
        with open(os.path.join(self.ws, "outside.txt"), "w") as f:
            f.write("outside\n")
        for p in (self.base, self.ws):
            os.chown(p, server.SCRIPT_UID, server.SCRIPT_GID)
        self._ws_dir = server.WS_DIR
        server.WS_DIR = os.path.realpath(self.ws)

    def tearDown(self):
        server.WS_DIR = self._ws_dir
        shutil.rmtree(self.base, ignore_errors=True)

    def run_script(self, code, lang="python", **kw):
        r = request(lang=lang, script="t.py" if lang == "python" else "t.js", **kw)
        run_dir = os.path.join(server.RUNS_DIR, r["run_id"])
        os.makedirs(run_dir)
        try:
            with open(os.path.join(run_dir, r["script"]), "w") as f:
                f.write(code)
            os.chown(run_dir, server.SCRIPT_UID, server.SCRIPT_GID)
            self.assertIsNone(server.validate(r))
            status, data = server.execute(r)
            self.assertEqual(status, 200, data)
            return data
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)

    def ws_grant(self, writable=False):
        return {"subdir": "proj", "writable": writable, "excludes": [".env", ".git"]}

    def test_isolation_without_grants(self):
        out = self.run_script(
            "import os\n"
            "print(os.getuid(), os.getgid(), len(os.listdir('/runs')), os.listdir('/ws'), os.listdir('/workspace'))\n"
            "print([p for p in os.listdir('/proc') if p.isdigit()])\n"
            "print([l.split()[1] for l in open('/proc/self/status') if l.startswith('CapEff')])\n")
        self.assertEqual(out["exit_code"], 0, out)
        lines = out["stdout"].splitlines()
        self.assertEqual(lines[0], f"{server.SCRIPT_UID} {server.SCRIPT_GID} 1 [] []")
        self.assertEqual(lines[1], "['1']")
        self.assertEqual(lines[2], "['0000000000000000']")

    def test_no_network_without_grant(self):
        out = self.run_script(
            "import socket\ntry:\n socket.create_connection(('1.1.1.1', 443), timeout=3); print('connected')\n"
            "except OSError as e: print('blocked')\n")
        self.assertEqual(out["stdout"].strip(), "blocked")

    def test_workspace_read_only_with_masks(self):
        out = self.run_script(
            "import os\nprint(sorted(os.listdir('/workspace')), repr(open('/workspace/.env').read()), "
            "os.listdir('/workspace/.git'), open('/workspace/data.txt').read().strip(), os.environ['MCP_WORKSPACE'])\n"
            "try:\n open('/workspace/new.txt', 'w')\nexcept OSError as e: print(e.strerror)\n",
            workspace=self.ws_grant())
        lines = out["stdout"].splitlines()
        self.assertEqual(lines[0], "['.env', '.git', 'data.txt'] '' [] data /workspace")
        self.assertEqual(lines[1], "Read-only file system")

    def test_workspace_writable_and_live_script(self):
        with open(os.path.join(self.ws, "proj", "w.py"), "w") as f:
            f.write("open('out.txt', 'w').write('x')\nprint(open('data.txt').read().strip())\n")
        r = request(script="w.py", script_base="workspace", workspace=self.ws_grant(True))
        run_dir = os.path.join(server.RUNS_DIR, r["run_id"])
        os.makedirs(run_dir)
        try:
            status, data = server.execute(r)
        finally:
            shutil.rmtree(run_dir, ignore_errors=True)
        self.assertEqual((status, data["exit_code"], data["stdout"].strip()), (200, 0, "data"), data)
        path = os.path.join(self.ws, "proj", "out.txt")
        self.assertTrue(os.path.isfile(path))
        if os.stat(self.base).st_uid == server.SCRIPT_UID:     # Docker Desktop bind mounts do not keep owners
            st = os.stat(path)
            self.assertEqual((st.st_uid, st.st_gid), (server.SCRIPT_UID, server.SCRIPT_GID))

    def test_masked_script_is_refused(self):
        r = request(script=".git/x.py", script_base="workspace", workspace=self.ws_grant())
        os.makedirs(os.path.join(server.RUNS_DIR, r["run_id"]))
        try:
            with open(os.path.join(self.ws, "proj", ".git", "x.py"), "w") as f:
                f.write("print(1)\n")
            status, data = server.execute(r)
        finally:
            shutil.rmtree(os.path.join(server.RUNS_DIR, r["run_id"]), ignore_errors=True)
        self.assertEqual(status, 400, data)

    def test_node_with_workspace(self):
        out = self.run_script(
            "const fs = require('fs');\nconsole.log(fs.readFileSync('/workspace/data.txt', 'utf8').trim());\n"
            "try { fs.readFileSync('/etc/hostname'); } catch (e) { console.log(e.code); }\n",
            lang="js", workspace=self.ws_grant())
        self.assertEqual(out["stdout"].split(), ["data", "ERR_ACCESS_DENIED"], out)
        self.assertTrue(out["node"].startswith("v"))

    def test_numeric_packages_work_under_the_memory_limit(self):
        out = self.run_script("import numpy, pandas\nprint(int(pandas.Series(numpy.arange(10)).sum()))\n")
        self.assertEqual((out["exit_code"], out["stdout"].strip()), (0, "45"), out)

    def test_timeout_kills_the_sandbox(self):
        out = self.run_script("import subprocess, time\nsubprocess.Popen(['sleep', '100'])\ntime.sleep(100)\n",
                              timeout=2)
        self.assertTrue(out["timed_out"])
        self.assertLess(out["duration_ms"], 5000)
        def comm(pid):
            with open(f"/proc/{pid}/comm") as f:
                return f.read().strip()
        alive = [p for p in os.listdir("/proc") if p.isdigit() and comm(p) == "sleep"]
        self.assertEqual(alive, [])

    @unittest.skipUnless(os.environ.get("RUNNER_NET_TESTS"), "set RUNNER_NET_TESTS=1 to test network grants")
    def test_network_profiles(self):
        code = ("import socket\nfor h in (('1.1.1.1', 443), (socket.gethostbyname('host.docker.internal'), 1)):\n"
                " try: socket.create_connection(h, timeout=3); print('open')\n"
                " except ConnectionRefusedError: print('reachable')\n"
                " except OSError as e: print('blocked' if e.errno in (101, 113) else e)\n")
        self.assertEqual(self.run_script(code, network="internet")["stdout"].split(), ["open", "blocked"])
        self.assertEqual(self.run_script(code, network="local")["stdout"].split(), ["blocked", "reachable"])
        self.assertEqual(self.run_script(code, network="all")["stdout"].split(), ["open", "reachable"])


if __name__ == "__main__":
    unittest.main()
