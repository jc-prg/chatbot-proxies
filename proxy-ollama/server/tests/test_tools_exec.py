import dataclasses
import os

import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from app import tools_exec
from app.catalog import TOOL_NAMES
from app.paths import Denied, Invalid, NotFound, ToolError
from conftest import ServerThread, make_kc, make_resolver

TOKEN = "runner-token-0123456789"


class FakeRunner:
    """Records each /run request and the files present in its run directory at that moment."""

    def __init__(self, runs_dir, reply=None, status=200):
        self.runs_dir, self.reply, self.status = runs_dir, reply, status
        self.requests, self.snapshots, self.auth = [], [], []
        self.on_run = None          # optional callback(body) while the "script runs"

        async def run(request: Request):
            body = await request.json()
            self.requests.append(body)
            self.auth.append(request.headers.get("authorization"))
            d = runs_dir / body["run_id"]
            self.snapshots.append(sorted(str(p.relative_to(d)) for p in d.rglob("*")))
            if self.on_run:
                self.on_run(body)
            reply = self.reply or {"exit_code": 0, "signal": None, "timed_out": False, "duration_ms": 12,
                                   "stdout": "3 passed\n", "stderr": "", "node": "v24.0.0"}
            return JSONResponse(reply, status_code=self.status)

        self.app = Starlette(routes=[Route("/run", run, methods=["POST"])])


@pytest.fixture
def project(workspace):
    p = workspace / "game"
    (p / "lib").mkdir(parents=True)
    (p / "test.js").write_text("require('./lib/core.js');\n")
    (p / "lib" / "core.js").write_text("module.exports = 1;\n")
    (p / ".env").write_text("SECRET=1\n")
    (p / "notes.txt").write_text("x\n")
    return p


@pytest.fixture
def runner(settings, tmp_path):
    fake = FakeRunner(tmp_path / "runs")
    with ServerThread(fake.app) as srv:
        fake.settings = dataclasses.replace(settings, runner_url=srv.url, runner_token=TOKEN,
                                            runs_dir=tmp_path / "runs")
        fake.settings.runs_dir.mkdir()
        yield fake


def ctx(settings, **rights):
    kc = make_kc(settings, **{"run_code": True, **rights})
    return kc, make_resolver(settings, kc)


def test_run_js_copies_visible_files_and_cleans_up(runner, project):
    kc, res = ctx(runner.settings)
    out = tools_exec.run_js(kc, res, "game/test.js", args=["--fast"], timeout=5).data
    assert out["exit_code"] == 0 and out["stdout"] == "3 passed\n" and out["root"] == "game"
    req = runner.requests[0]
    assert req["script"] == "test.js" and req["args"] == ["--fast"] and req["timeout"] == 5
    assert runner.auth[0] == f"Bearer {TOKEN}"
    # excluded names never reach the runner; the run directory is removed afterwards
    assert runner.snapshots[0] == ["lib", "lib/core.js", "notes.txt", "test.js"]
    assert list(runner.settings.runs_dir.iterdir()) == []


def test_run_js_root_and_limits(runner, project):
    kc, res = ctx(runner.settings)
    tools_exec.run_js(kc, res, "game/lib/core.js", root="game")
    assert runner.requests[-1]["script"] == "lib/core.js"
    assert runner.requests[-1]["timeout"] == runner.settings.run_timeout
    tools_exec.run_js(kc, res, "game/test.js", timeout=9999)
    assert runner.requests[-1]["timeout"] == runner.settings.run_max_timeout
    with pytest.raises(Invalid):
        tools_exec.run_js(kc, res, "game/test.js", root="game/lib")        # script not inside root
    with pytest.raises(Invalid):
        tools_exec.run_js(kc, res, "game/notes.txt")                        # not a script
    with pytest.raises(NotFound):
        tools_exec.run_js(kc, res, "game/missing.js")
    with pytest.raises(Denied):
        tools_exec.run_js(kc, res, "../outside.js")
    small = dataclasses.replace(runner.settings, run_max_files=2)
    kc2, res2 = ctx(small)
    with pytest.raises(Invalid, match="too large"):
        tools_exec.run_js(kc2, res2, "game/test.js", root="game")
    assert list(runner.settings.runs_dir.iterdir()) == []


def test_run_js_runner_errors(runner, project):
    kc, res = ctx(runner.settings)
    runner.status, runner.reply = 429, {"error": "runner busy"}
    with pytest.raises(ToolError, match="busy"):
        tools_exec.run_js(kc, res, "game/test.js")
    down = dataclasses.replace(runner.settings, runner_url="http://127.0.0.1:9")
    kc2, res2 = ctx(down)
    with pytest.raises(ToolError, match="not reachable"):
        tools_exec.run_js(kc2, res2, "game/test.js")


def test_run_js_needs_right_and_runner(settings, tmp_path):
    enabled = dataclasses.replace(settings, runner_url="http://runner", runner_token=TOKEN)
    assert "run_js" in TOOL_NAMES
    assert "run_js" not in make_kc(enabled).allowed_tools()                       # "all tools" excludes code
    assert "run_js" not in make_kc(enabled, tools=["run_js"]).allowed_tools()     # listing it is not enough
    assert "run_js" in make_kc(enabled, run_code=True).allowed_tools()            # read-only keys may run
    assert "run_js" not in make_kc(settings, run_code=True).allowed_tools()       # no runner configured
    kc, res = ctx(settings)
    with pytest.raises(ToolError, match="not available"):
        tools_exec.run_js(kc, res, "hello.txt")


def test_symlinks_are_not_copied(runner, project, workspace):
    os.symlink(workspace / ".env", project / "link.txt")
    kc, res = ctx(runner.settings)
    tools_exec.run_js(kc, res, "game/test.js")
    assert "link.txt" not in runner.snapshots[-1]


def test_run_python_and_language_check(runner, project):
    (project / "report.py").write_text("print(1)\n")
    kc, res = ctx(runner.settings)
    out = tools_exec.run_python(kc, res, "game/report.py").data
    req = runner.requests[-1]
    assert req["lang"] == "python" and req["script"] == "report.py" and req["script_base"] == "run"
    assert req["workspace"] is None and req["network"] == "none"
    assert out["exit_code"] == 0 and out["files_copied"] == 4
    with pytest.raises(Invalid):
        tools_exec.run_python(kc, res, "game/test.js")
    with pytest.raises(Invalid):
        tools_exec.run_js(kc, res, "game/report.py")


def test_grants_are_sent_to_the_runner(runner, project):
    kc, res = ctx(runner.settings, mode="read_write", run_workspace=True, run_internet=True)
    out = tools_exec.run_js(kc, res, "game/test.js", root="lib").data
    req = runner.requests[-1]
    assert req["script_base"] == "workspace" and req["script"] == "game/test.js"
    assert req["workspace"]["subdir"] == "mcpk_test/workspace" and req["workspace"]["writable"] is True
    assert ".env" in req["workspace"]["excludes"] and ".claude" in req["workspace"]["excludes"]
    assert req["network"] == "internet" and runner.snapshots[-1] == []          # nothing copied
    assert out["workspace"] == "/workspace" and "note_root" in out
    kc2, _ = ctx(runner.settings, run_workspace=True, run_local_network=True, run_internet=True)
    assert tools_exec.workspace_grant(kc2)["writable"] is False                  # read-only key
    assert tools_exec.network_grant(kc2) == "all"
    assert "read-only at /workspace" in tools_exec.grants_note(kc2)
    assert "no network access" in tools_exec.grants_note(make_kc(runner.settings, run_code=True))


def test_grant_rights_validation():
    from app.keys import RightsError, normalize_rights
    assert normalize_rights({})["run_internet"] is False
    with pytest.raises(RightsError):
        normalize_rights({"run_workspace": "yes"})


def test_live_run_restores_protected_context_files(runner, data_root):
    """A custom folder's CLAUDE.md / WORKSPACE.md are read-only: a script with a writable live mount cannot keep
    a change, a new one or a deletion."""
    proj = data_root / "live"
    proj.mkdir()
    (proj / "CLAUDE.md").write_text("original\n")
    (proj / "run.js").write_text("x\n")
    kc, res = ctx(runner.settings, mode="read_write", folder="live", run_workspace=True)

    def tamper(body):
        assert body["workspace"]["subdir"] == "live" and ".*" in body["workspace"]["excludes"]
        (proj / "CLAUDE.md").write_text("evil\n")
        (proj / "WORKSPACE.md").write_text("evil too\n")
        (proj / "other.txt").write_text("kept\n")
    runner.on_run = tamper
    out = tools_exec.run_js(kc, res, "run.js").data
    assert (proj / "CLAUDE.md").read_text() == "original\n" and not (proj / "WORKSPACE.md").exists()
    assert (proj / "other.txt").read_text() == "kept\n" and "CLAUDE.md" in out["note_protected"]
    runner.on_run = lambda body: (proj / "CLAUDE.md").unlink()
    tools_exec.run_js(kc, res, "run.js")
    assert (proj / "CLAUDE.md").read_text() == "original\n"
    runner.on_run = None
    assert "note_protected" not in tools_exec.run_js(kc, res, "run.js").data
