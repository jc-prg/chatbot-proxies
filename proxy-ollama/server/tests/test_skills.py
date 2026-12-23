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


def key_pdf(base):
    d = skill(base, ".skills", "pdf", description="Key pdf.", body="# Key pdf\nUse x.\n",
              extra="allowed-tools: read_file, Bash(git:*)")
    (d / "scripts").mkdir()
    (d / "scripts" / "run.js").write_text("console.log(1)\n")
    (d / ".env").write_text("SECRET=1\n")
    (d / "ref.md").write_text("reference\n")
    return d


@pytest.fixture
def key_dir(data_root, workspace):
    return data_root / "mcpk_test"


@pytest.fixture
def skilled(data_root, key_dir):
    """Shared skills pdf + shared, the key's own pdf (wins). Returns the key folder."""
    skill(data_root / ".shared", ".skills", "pdf", description="Shared pdf.")
    skill(data_root / ".shared", ".skills", "shared", description="Shared skill.")
    skill(key_dir, ".claude/skills", "old", description="No longer read.")
    key_pdf(key_dir)
    return key_dir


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

def test_precedence_and_conflicts(settings, skilled):
    kc = make_kc(settings, skills=True)
    idx = skills.discover(kc)
    assert set(idx.skills) == {"pdf", "shared"}                       # .claude/skills is not read any more
    assert idx.skills["pdf"].location == "mcpk_test/.skills/pdf" and idx.skills["pdf"].origin == "key"
    assert idx.skills["shared"].origin == "shared" and idx.skills["shared"].location == ".shared/.skills/shared"
    assert idx.conflicts == [{"name": "pdf", "used": "mcpk_test/.skills/pdf", "shadowed": [".shared/.skills/pdf"]}]
    assert idx.skills["pdf"].allowed_tools == ["read_file", "Bash(git:*)"]


def test_invalid_skills_are_reported(settings, key_dir):
    skill(key_dir, ".skills", "nodesc", description=None)
    skill(key_dir, ".skills", "badname", name="Bad Name")
    skill(key_dir, ".skills", "renamed", name="other-name")
    d = key_dir / ".skills" / "broken"
    d.mkdir()
    (d / "SKILL.md").write_text("---\nname: [unclosed\n---\n")
    big = skill(key_dir, ".skills", "big")
    (big / "SKILL.md").write_text("---\ndescription: x\n---\n" + "x" * (skills.MAX_SKILL_FILE_BYTES + 1))
    (key_dir / ".skills" / "nofile").mkdir()
    idx = skills.discover(make_kc(settings, skills=True))
    assert set(idx.skills) == {"other-name"}
    assert {i["location"] for i in idx.invalid} == {f"mcpk_test/.skills/{n}" for n in ("nodesc", "badname",
                                                                                        "broken", "big")}


def test_available_applies_the_right(settings, skilled):
    assert skills.available(make_kc(settings)).skills == {}
    idx = skills.available(make_kc(settings, skills=["shared"]))
    assert set(idx.skills) == {"shared"} and idx.conflicts == []
    with pytest.raises(NotFound):
        skills.get(make_kc(settings, skills=["shared"]), "pdf")


def test_skill_folders_hidden_from_file_tools(settings, project):
    # a custom folder holds .skills next to the user files; even when EXCLUDE_NAMES does not list them
    key_pdf(project)
    skill(project / ".claude", "skills", "pdf")
    s = dataclasses.replace(settings, exclude_names=[".env"])
    kc = make_kc(s, mode="read_write", skills=True, folder="proj")
    res = make_resolver(s, kc)
    names = [e["path"] for e in tools_fs.list_dir(kc, res, ".").data["entries"]]
    assert ".skills" not in names and ".claude" not in names
    with pytest.raises(NotFound):
        tools_fs.read_file(kc, res, ".skills/pdf/SKILL.md")
    with pytest.raises(NotFound):
        tools_fs.write_file(kc, res, ".claude/skills/pdf/SKILL.md", "x", overwrite=True)


def test_symlinked_container_and_skill_are_ignored(settings, data_root, key_dir, tmp_path):
    target = tmp_path / "elsewhere"
    skill(target, "", "evil")
    os.symlink(target, key_dir / ".skills")
    (data_root / ".shared" / ".skills").mkdir(parents=True)
    os.symlink(target / "evil", data_root / ".shared" / ".skills" / "evil")
    assert skills.discover(make_kc(settings, skills=True)).skills == {}


def test_for_container_still_checks_base_and_folder(settings, data_root, key_dir):
    (data_root / ".git" / ".skills").mkdir(parents=True)
    with pytest.raises(Denied):
        Resolver.for_container(data_root, ".git", ".skills", [".git"])
    with pytest.raises(Invalid):
        Resolver.for_container(data_root, "mcpk_test", "skills", [])           # not a server folder
    skill(key_dir, ".skills", ".git")
    assert skills.discover(make_kc(settings, skills=True)).skills == {}


# ---------------------------------------------------------------- tools

def test_load_and_read_skill_file(settings, skilled):
    kc = make_kc(settings, skills=True)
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


def test_load_skill_respects_read_limit(settings, key_dir):
    skill(key_dir, ".skills", "long", body="y" * 5000)
    out = tools_skills.load_skill(make_kc(settings, skills=True), None, "long").data
    assert out["truncated"] and len(out["content"]) == settings.max_read_bytes


def test_run_skill_script(runner, skilled):  # noqa: F811
    (skilled / "workspace" / "data").mkdir()
    (skilled / "workspace" / "data" / "in.txt").write_text("x\n")
    kc = make_kc(runner.settings, skills=True, run_code=True)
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
    (skilled / ".skills" / "pdf" / "scripts" / "conv.py").write_text("print(1)\n")
    kc = make_kc(runner.settings, skills=True, run_code=True, run_workspace=True)
    out = tools_skills.run_skill_script(kc, res, "pdf", "scripts/conv.py", workspace_root="data").data
    req = runner.requests[-1]
    assert req["lang"] == "python" and req["script"] == "skill/scripts/conv.py" and req["script_base"] == "run"
    assert req["workspace"]["subdir"] == "mcpk_test/workspace" and "workspace/in.txt" not in runner.snapshots[-1]
    assert out["workspace"] == "/workspace" and "note_workspace_root" in out


# ---------------------------------------------------------------- over MCP and the admin API

def test_skills_over_mcp_and_admin(servers, data_root, project):  # noqa: F811
    mcp_url, admin_url = servers
    skill(data_root / ".shared", ".skills", "shared", description="Shared skill.")
    skill(data_root / ".shared", ".skills", "pdf", description="Shared pdf.")
    key_pdf(project)
    _, plain = create_key(admin_url)
    key_id, secret = create_key(admin_url, folder="proj", skills=["pdf"])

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


def test_create_skill_writes_a_loadable_skill(settings, key_dir):
    kc = make_kc(settings, mode="read_write", skills=True, create_skills=True)
    out = tools_skills.create_skill(kc, None, "csv-sum", "Sum up\n a CSV file.", "\n# Steps\n1. Read it.\n",
                                    allowed_tools=["read_file", "run_python"],
                                    files=[{"path": "scripts/sum.py", "content": "print(1)\n"},
                                           {"path": "data.bin", "content": "AAE=", "encoding": "base64"}]).data
    assert out["created"] and out["files"] == ["scripts/sum.py", "data.bin", "SKILL.md"]
    folder = key_dir / ".skills" / "csv-sum"
    assert oct(folder.parent.stat().st_mode & 0o777) == "0o700"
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
    kc = make_kc(settings, mode="read_write", skills=["mine", "shared"], create_skills=True)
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
    assert not (skilled / ".skills" / "mine").exists()     # nothing written on errors
    # a shared skill of the same name is not changed; with overwrite the key's own copy shadows it
    with pytest.raises(Invalid, match=r"\.shared/\.skills/shared"):
        tools_skills.create_skill(kc, None, "shared", "d", "i")
    out = tools_skills.create_skill(kc, None, "shared", "Mine.", "i", overwrite=True).data
    assert out["shadows"] == ".shared/.skills/shared"
    assert (skilled.parent / ".shared" / ".skills" / "shared" / "SKILL.md").read_text().count("Shared skill.") == 1
    assert skills.get(kc, "shared").origin == "key"


def test_create_skill_refuses_symlinked_container(settings, key_dir, tmp_path):
    (tmp_path / "elsewhere").mkdir()
    os.symlink(tmp_path / "elsewhere", key_dir / ".skills")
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
