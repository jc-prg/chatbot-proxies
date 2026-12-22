import dataclasses
import json
import os

import anyio
import pytest

from app import skills, tools_fs, tools_skills
from app.keys import RightsError, normalize_rights
from app.paths import Denied, Invalid, NotFound, Resolver
from conftest import make_kc, make_resolver
from test_http import admin, create_key, run, servers  # noqa: F401 - fixture
from test_tools_exec import FakeRunner, runner  # noqa: F401 - fixture


def skill(root, container, folder, name=None, description="Does things.", body="Do it.\n", extra=""):
    d = root / container / folder
    d.mkdir(parents=True, exist_ok=True)
    head = ["---"]
    if name is not None:
        head.append(f"name: {name}")
    if description is not None:
        head.append(f"description: {description}")
    if extra:
        head.append(extra)
    head.append("---")
    (d / "SKILL.md").write_text("\n".join(head) + "\n" + body)
    return d


@pytest.fixture
def skilled(workspace):
    skill(workspace, ".skills", "pdf", description="Workspace dot-skills pdf.")
    skill(workspace, ".claude/skills", "pdf", description="Workspace claude pdf.")
    skill(workspace, ".skills", "shared", description="Shared skill.")
    sub = skill(workspace / "sub", ".claude/skills", "pdf", description="Key pdf.", body="# Key pdf\nUse x.\n",
                extra="allowed-tools: read_file, Bash(git:*)")
    (sub / "scripts").mkdir()
    (sub / "scripts" / "run.js").write_text("console.log(1)\n")
    (sub / ".env").write_text("SECRET=1\n")
    (sub / "ref.md").write_text("reference\n")
    return workspace


# ---------------------------------------------------------------- rights

def test_skills_right_normalization():
    assert normalize_rights({})["skills"] is False
    assert normalize_rights({"skills": True})["skills"] is True
    assert normalize_rights({"skills": "pdf, shared,pdf"})["skills"] == ["pdf", "shared"]
    assert normalize_rights({"skills": []})["skills"] is False
    with pytest.raises(RightsError):
        normalize_rights({"skills": ["Bad Name"]})
    with pytest.raises(RightsError):
        normalize_rights({"skills": 3})


def test_skill_tools_need_the_right(settings):
    enabled = dataclasses.replace(settings, runner_url="http://runner", runner_token="t")
    assert "list_skills" not in make_kc(enabled).allowed_tools()                        # not part of "all tools"
    assert "load_skill" not in make_kc(enabled, tools=["load_skill"]).allowed_tools()   # listing is not enough
    allowed = make_kc(enabled, skills=True).allowed_tools()
    assert {"list_skills", "load_skill", "read_skill_file"} <= set(allowed) and "run_skill_script" not in allowed
    assert "run_skill_script" in make_kc(enabled, skills=["pdf"], run_code=True).allowed_tools()
    assert "run_js" not in make_kc(enabled, skills=True).allowed_tools()


# ---------------------------------------------------------------- discovery

def test_precedence_and_conflicts_for_subdir_key(settings, skilled):
    kc = make_kc(settings, subdir="sub", skills=True)
    idx = skills.discover(kc)
    assert set(idx.skills) == {"pdf", "shared"}
    assert idx.skills["pdf"].location == "sub/.claude/skills/pdf" and idx.skills["pdf"].origin == "key"
    assert idx.skills["shared"].origin == "workspace"
    assert idx.conflicts == [{"name": "pdf", "used": "sub/.claude/skills/pdf",
                              "shadowed": [".claude/skills/pdf", ".skills/pdf"]}]
    assert idx.skills["pdf"].allowed_tools == ["read_file", "Bash(git:*)"]


def test_root_key_prefers_claude_skills(settings, skilled):
    idx = skills.discover(make_kc(settings, skills=True))
    assert idx.skills["pdf"].location == ".claude/skills/pdf"
    assert idx.conflicts[0]["shadowed"] == [".skills/pdf"]


def test_invalid_skills_are_reported(settings, workspace):
    skill(workspace, ".skills", "nodesc", description=None)
    skill(workspace, ".skills", "badname", name="Bad Name")
    skill(workspace, ".skills", "renamed", name="other-name")
    d = workspace / ".skills" / "broken"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: [unclosed\n---\n")
    big = skill(workspace, ".skills", "big")
    (big / "SKILL.md").write_text("---\ndescription: x\n---\n" + "x" * (skills.MAX_SKILL_FILE_BYTES + 1))
    (workspace / ".skills" / "nofile").mkdir()
    idx = skills.discover(make_kc(settings, skills=True))
    assert set(idx.skills) == {"other-name"}
    assert {i["location"] for i in idx.invalid} == {".skills/nodesc", ".skills/badname", ".skills/broken",
                                                     ".skills/big"}


def test_available_applies_the_right(settings, skilled):
    assert skills.available(make_kc(settings, subdir="sub")).skills == {}
    idx = skills.available(make_kc(settings, subdir="sub", skills=["shared"]))
    assert set(idx.skills) == {"shared"} and idx.conflicts == []
    with pytest.raises(NotFound):
        skills.get(make_kc(settings, subdir="sub", skills=["shared"]), "pdf")


def test_skill_folders_hidden_from_file_tools(settings, skilled):
    # even when EXCLUDE_NAMES does not list them
    s = dataclasses.replace(settings, exclude_names=[".env"])
    kc = make_kc(s, mode="read_write", skills=True)
    res = make_resolver(s, kc)
    names = [e["path"] for e in tools_fs.list_dir(kc, res, ".").data["entries"]]
    assert ".skills" not in names and ".claude" not in names
    with pytest.raises(NotFound):
        tools_fs.read_file(kc, res, ".skills/shared/SKILL.md")
    with pytest.raises(NotFound):
        tools_fs.write_file(kc, res, ".claude/skills/pdf/SKILL.md", "x", overwrite=True)


def test_symlinked_container_and_skill_are_ignored(settings, workspace, tmp_path):
    target = tmp_path / "elsewhere"
    skill(target, "", "evil")
    os.symlink(target, workspace / ".skills")
    (workspace / ".claude" / "skills").mkdir(parents=True)
    os.symlink(target / "evil", workspace / ".claude" / "skills" / "evil")
    assert skills.discover(make_kc(settings, skills=True)).skills == {}


def test_for_skills_still_checks_base_and_folder(settings, workspace):
    with pytest.raises(Denied):
        Resolver.for_skills(workspace, ".git", ".skills", [".git"])
    skill(workspace, ".skills", ".git")
    assert skills.discover(make_kc(settings, skills=True)).skills == {}


# ---------------------------------------------------------------- tools

def test_load_and_read_skill_file(settings, skilled):
    kc = make_kc(settings, subdir="sub", skills=True)
    out = tools_skills.load_skill(kc, None, "pdf").data
    assert out["content"] == "# Key pdf\nUse x.\n" and out["origin"] == "key"
    assert out["files"] == ["ref.md", "scripts/run.js"]                      # .env is excluded, SKILL.md left out
    assert out["allowed_tools"] == ["read_file", "Bash(git:*)"]
    ref = tools_skills.read_skill_file(kc, None, "pdf", "ref.md").data
    assert ref["content"] == "reference\n" and ref["path"] == "ref.md" and ref["skill"] == "pdf"
    with pytest.raises(NotFound):
        tools_skills.read_skill_file(kc, None, "pdf", ".env")
    with pytest.raises(Denied):
        tools_skills.read_skill_file(kc, None, "pdf", "../../SKILL.md")
    listed = tools_skills.list_skills(kc, None).data
    assert [s["name"] for s in listed["skills"]] == ["pdf", "shared"]
    assert "exists more than once" in listed["warnings"][0]


def test_load_skill_respects_read_limit(settings, workspace):
    skill(workspace, ".skills", "long", body="y" * 5000)
    out = tools_skills.load_skill(make_kc(settings, skills=True), None, "long").data
    assert out["truncated"] and len(out["content"]) == settings.max_read_bytes


def test_run_skill_script(runner, skilled):  # noqa: F811
    (skilled / "sub" / "data").mkdir()
    (skilled / "sub" / "data" / "in.txt").write_text("x\n")
    kc = make_kc(runner.settings, subdir="sub", skills=True, run_code=True)
    res = make_resolver(runner.settings, kc)
    out = tools_skills.run_skill_script(kc, res, "pdf", "scripts/run.js", args=["a"], workspace_root="data").data
    assert out["exit_code"] == 0 and out["skill"] == "pdf" and out["workspace_root"] == "data"
    assert runner.requests[-1]["script"] == "skill/scripts/run.js" and runner.requests[-1]["args"] == ["a"]
    assert runner.snapshots[-1] == ["skill", "skill/SKILL.md", "skill/ref.md", "skill/scripts",
                                    "skill/scripts/run.js", "workspace", "workspace/in.txt"]
    with pytest.raises(NotFound):
        tools_skills.run_skill_script(kc, res, "pdf", "missing.js")
    assert list(runner.settings.runs_dir.iterdir()) == []
    # python scripts; with the workspace grant the key root is mounted live instead of copying workspace_root
    (skilled / "sub" / ".claude" / "skills" / "pdf" / "scripts" / "conv.py").write_text("print(1)\n")
    kc = make_kc(runner.settings, subdir="sub", skills=True, run_code=True, run_workspace=True)
    out = tools_skills.run_skill_script(kc, res, "pdf", "scripts/conv.py", workspace_root="data").data
    req = runner.requests[-1]
    assert req["lang"] == "python" and req["script"] == "skill/scripts/conv.py" and req["script_base"] == "run"
    assert req["workspace"]["subdir"] == "sub" and "workspace/in.txt" not in runner.snapshots[-1]
    assert out["workspace"] == "/workspace" and "note_workspace_root" in out


# ---------------------------------------------------------------- over MCP and the admin API

def test_skills_over_mcp_and_admin(servers, skilled):  # noqa: F811
    mcp_url, admin_url = servers
    _, plain = create_key(admin_url, subdir="sub")
    key_id, secret = create_key(admin_url, subdir="sub", skills=["pdf"])

    async def tools(s):
        return [t.name for t in (await s.list_tools()).tools]

    assert "list_skills" not in run(mcp_url, plain, tools)

    async def body(s):
        names = await tools(s)
        listed = await s.call_tool("list_skills", {})
        loaded = await s.call_tool("load_skill", {"name": "pdf"})
        other = await s.call_tool("load_skill", {"name": "shared"})
        return names, listed, loaded, other

    names, listed, loaded, other = run(mcp_url, secret, body)
    assert "load_skill" in names and "run_skill_script" not in names
    assert [s["name"] for s in json.loads(listed.content[0].text)["skills"]] == ["pdf"]
    assert loaded.content[1].text == "# Key pdf\nUse x.\n"
    assert other.isError and "unknown skill" in other.content[0].text

    status, data = admin(admin_url, "GET", f"/api/keys/{key_id}/skills")
    assert status == 200 and data["enabled"]
    assert {(s["name"], s["allowed"]) for s in data["skills"]} == {("pdf", True), ("shared", False)}
    assert data["conflicts"][0]["name"] == "pdf" and data["warnings"]
    _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}&tool=load_skill")
    assert all("Key pdf" not in json.dumps(l) for l in logs["logs"])


# ---------------------------------------------------------------- create_skill

def test_create_skill_needs_its_own_right(settings):
    assert "create_skill" not in make_kc(settings, mode="read_write", skills=True).allowed_tools()
    assert "create_skill" not in make_kc(settings, skills=True, create_skills=True).allowed_tools()   # read-only
    assert "create_skill" not in make_kc(settings, mode="read_write", create_skills=True).allowed_tools()
    assert "create_skill" in make_kc(settings, mode="read_write", skills=True, create_skills=True).allowed_tools()
    with pytest.raises(RightsError):
        normalize_rights({"create_skills": "yes"})


def test_create_skill_writes_a_loadable_skill(settings, workspace):
    kc = make_kc(settings, mode="read_write", subdir="sub", skills=True, create_skills=True)
    out = tools_skills.create_skill(kc, None, "csv-sum", "Sum up\n a CSV file.", "\n# Steps\n1. Read it.\n",
                                    allowed_tools=["read_file", "run_python"],
                                    files=[{"path": "scripts/sum.py", "content": "print(1)\n"},
                                           {"path": "data.bin", "content": "AAE=", "encoding": "base64"}]).data
    assert out["created"] and out["files"] == ["scripts/sum.py", "data.bin", "SKILL.md"]
    folder = workspace / "sub" / ".claude" / "skills" / "csv-sum"
    assert (folder / "data.bin").read_bytes() == b"\x00\x01"
    loaded = tools_skills.load_skill(kc, None, "csv-sum").data
    assert loaded["description"] == "Sum up a CSV file." and loaded["content"] == "# Steps\n1. Read it.\n"
    assert loaded["allowed_tools"] == ["read_file", "run_python"] and loaded["origin"] == "key"
    assert loaded["files"] == ["data.bin", "scripts/sum.py"]
    # exists: refused without overwrite; with it SKILL.md and the given files change, others stay
    with pytest.raises(Invalid, match="already exists"):
        tools_skills.create_skill(kc, None, "csv-sum", "x", "y")
    out = tools_skills.create_skill(kc, None, "csv-sum", "New.", "New steps.", overwrite=True).data
    assert not out["created"] and (folder / "data.bin").exists()
    assert tools_skills.load_skill(kc, None, "csv-sum").data["content"] == "New steps.\n"


def test_create_skill_checks(settings, skilled):
    kc = make_kc(settings, mode="read_write", subdir="sub", skills=["mine", "shared"], create_skills=True)
    with pytest.raises(Denied, match="not permitted"):
        tools_skills.create_skill(kc, None, "other", "d", "i")
    for files, msg in (([{"path": ".env", "content": "x"}], "excluded"),
                       ([{"path": "SKILL.md", "content": "x"}], "SKILL.md"),
                       ([{"path": "../x", "content": "x"}], "'..'"),
                       ([{"path": "a", "content": "x"}, {"path": "./a", "content": "y"}], "twice"),
                       ([{"path": "big", "content": "x" * 1001}], "write limit")):
        with pytest.raises((Invalid, Denied), match=msg):
            tools_skills.create_skill(kc, None, "mine", "d", "i", files=files)
    with pytest.raises(Invalid):
        tools_skills.create_skill(kc, None, "mine", "   ", "i")
    assert not (skilled / "sub" / ".claude" / "skills" / "mine").exists()     # nothing written on errors
    # a workspace skill of the same name is not changed; with overwrite the key's own copy shadows it
    with pytest.raises(Invalid, match=r"\.skills/shared"):
        tools_skills.create_skill(kc, None, "shared", "d", "i")
    out = tools_skills.create_skill(kc, None, "shared", "Mine.", "i", overwrite=True).data
    assert out["shadows"] == ".skills/shared"
    assert (skilled / ".skills" / "shared" / "SKILL.md").read_text().count("Shared skill.") == 1
    assert skills.get(kc, "shared").origin == "key"


def test_create_skill_refuses_symlinked_container(settings, workspace, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    (workspace / ".claude").mkdir()
    os.symlink(tmp_path / "elsewhere", workspace / ".claude" / "skills")
    kc = make_kc(settings, mode="read_write", skills=True, create_skills=True)
    with pytest.raises(Denied):
        tools_skills.create_skill(kc, None, "x", "d", "i")
    assert list((tmp_path / "elsewhere").iterdir()) == []


def test_create_skill_over_mcp_logs_no_content(servers, workspace):  # noqa: F811
    mcp_url, admin_url = servers
    key_id, secret = create_key(admin_url, mode="read_write", skills=True, create_skills=True)

    async def body(s):
        names = [t.name for t in (await s.list_tools()).tools]
        made = await s.call_tool("create_skill", {"name": "notes", "description": "Take notes.",
                                                  "instructions": "TOPSECRET steps",
                                                  "files": [{"path": "t.md", "content": "TOPSECRET file"}]})
        loaded = await s.call_tool("load_skill", {"name": "notes"})
        return names, made, loaded

    names, made, loaded = run(mcp_url, secret, body)
    assert "create_skill" in names and not made.isError
    assert loaded.content[1].text == "TOPSECRET steps\n"
    _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}&tool=create_skill")
    assert logs["logs"] and all("TOPSECRET" not in json.dumps(l) for l in logs["logs"])
