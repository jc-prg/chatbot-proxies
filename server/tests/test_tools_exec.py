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

        async def run(request: Request):
            body = await request.json()
            self.requests.append(body)
            self.auth.append(request.headers.get("authorization"))
            d = runs_dir / body["run_id"]
            self.snapshots.append(sorted(str(p.relative_to(d)) for p in d.rglob("*")))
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
