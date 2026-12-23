"""Key folders (docs/dir-structure.md): custom folders, read-only context files, GET /context, temporary tools."""

import json
import time

import httpx
import pytest

from app import folders, tools_fs, tools_temp
from app.db import Database
from app.paths import Denied, Invalid, NotFound
from conftest import make_kc, make_resolver
from test_http import admin, create_key, run, servers  # noqa: F401 - fixture
from test_tools_exec import runner  # noqa: F401 - fixture


# ---------------------------------------------------------------------------- custom folders

def test_custom_folder_hides_dot_entries_and_protects_context(settings, project):
    (project / "CLAUDE.md").write_text("context\n")
    (project / "sub" / ".hidden").write_text("x\n")
    kc = make_kc(settings, mode="read_write", folder="proj")
    res = make_resolver(settings, kc)
    names = [e["path"] for e in tools_fs.list_dir(kc, res, ".", recursive=True).data["entries"]]
    assert "CLAUDE.md" in names and "sub/inner.txt" in names
    assert not any(n.split("/")[-1].startswith(".") for n in names)
    assert tools_fs.read_file(kc, res, "CLAUDE.md").data["content"] == "context\n"     # readable
    with pytest.raises(NotFound):
        tools_fs.read_file(kc, res, "sub/.hidden")
    with pytest.raises(NotFound):
        tools_fs.write_file(kc, res, ".gitignore", "x")
    for call in (lambda: tools_fs.write_file(kc, res, "CLAUDE.md", "evil", overwrite=True),
                 lambda: tools_fs.write_file(kc, res, "workspace.md", "new"),            # case-insensitive
                 lambda: tools_fs.delete_file(kc, res, "CLAUDE.md"),
                 lambda: tools_fs.rename_file(kc, res, "CLAUDE.md", "x.md"),
                 lambda: tools_fs.rename_file(kc, res, "hello.txt", "CLAUDE.md", overwrite=True),
                 lambda: tools_fs.copy_file(kc, res, "hello.txt", "WORKSPACE.md"),
                 lambda: tools_fs.create_dir(kc, res, "WORKSPACE.md")):
        with pytest.raises(Denied, match="read-only"):
            call()
    assert (project / "CLAUDE.md").read_text() == "context\n" and not (project / "WORKSPACE.md").exists()
    # the same names further down are ordinary files
    assert tools_fs.write_file(kc, res, "sub/CLAUDE.md", "fine").data["written"]


def test_default_folder_keeps_dot_files_and_context_outside(settings, workspace):
    (workspace.parent / "CLAUDE.md").write_text("context\n")
    kc = make_kc(settings, mode="read_write")
    res = make_resolver(settings, kc)
    assert tools_fs.write_file(kc, res, ".gitignore", "x").data["written"]     # dot files are fine here
    assert tools_fs.write_file(kc, res, "CLAUDE.md", "just a file").data["written"]
    assert (workspace.parent / "CLAUDE.md").read_text() == "context\n"
    with pytest.raises(Denied):
        tools_fs.read_file(kc, res, "../CLAUDE.md")


def test_normalize_custom():
    assert folders.normalize_custom(" a/b/ ", []) == "a/b"
    assert folders.normalize_custom("a//./b", []) == "a/b"
    assert folders.normalize_custom("", []) == ""
    for bad in ("../x", "/abs", "a/.b", ".shared", "mcpk_x", "MCPK_y/z", 5):
        with pytest.raises(folders.FolderError):
            folders.normalize_custom(bad, [])
    assert folders.overlaps("a/b", "A/B/c") and not folders.overlaps("a/b", "a/bc")


# ---------------------------------------------------------------------------- context

def test_context_api(servers, data_root, project):  # noqa: F811
    mcp_url, admin_url = servers
    key_id, secret = create_key(admin_url, folder="proj")
    get = lambda: httpx.get(mcp_url + "/context", headers={"X-API-Key": secret})   # noqa: E731
    assert get().json()["files"] == []
    assert admin(admin_url, "PUT", "/api/context/shared", json={"text": "Shared rules."})[0] == 200
    assert admin(admin_url, "PUT", f"/api/keys/{key_id}/context/CLAUDE.md", json={"text": "Key rules."})[0] == 200
    (project / "WORKSPACE.md").write_text("Workspace notes.\n")
    out = get().json()
    assert [(f["name"], f["text"]) for f in out["files"]] == [
        (".shared/CLAUDE.md", "Shared rules."), ("CLAUDE.md", "Key rules."), ("WORKSPACE.md", "Workspace notes.\n")]
    assert out["truncated"] is False and out["etag"]
    status, ctx = admin(admin_url, "GET", f"/api/keys/{key_id}/context")
    assert ctx["custom"] and ctx["files"]["WORKSPACE.md"] == "Workspace notes.\n"
    assert admin(admin_url, "PUT", f"/api/keys/{key_id}/context/OTHER.md", json={"text": "x"})[0] == 404
    assert admin(admin_url, "PUT", f"/api/keys/{key_id}/context/WORKSPACE.md", json={"text": ""})[1]["deleted"]
    assert not (project / "WORKSPACE.md").exists()
    _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}")
    ctx_logs = [l for l in logs["logs"] if l["event"] == "context"]
    assert ctx_logs and all("rules" not in json.dumps(l) for l in ctx_logs)
    assert httpx.get(mcp_url + "/context").status_code == 401


def test_context_limit(settings, project):
    (project / "CLAUDE.md").write_text("a" * 2000)
    (project / "WORKSPACE.md").write_text("b" * 2000)
    settings.context_max_bytes = 2500
    from app.mcp_app import read_context
    out = read_context(make_kc(settings, folder="proj"))
    assert out["truncated"] and sum(f["bytes"] for f in out["files"]) == 2500


# ---------------------------------------------------------------------------- temporary tools

def tool_kc(s, **rights):
    return make_kc(s, **{"mode": "read_write", "run_code": True, **rights})


def test_temp_tool_rights(settings):
    import dataclasses
    on = dataclasses.replace(settings, runner_url="http://r", runner_token="t")
    assert "save_temp_tool" not in make_kc(on, mode="read_write").allowed_tools()          # needs run_code
    assert set(tools_temp.TEMP_TOOL_NAMES) - {"promote_temp_tool"} <= set(tool_kc(on).allowed_tools())
    ro = make_kc(on, run_code=True).allowed_tools()
    assert "list_temp_tools" in ro and "run_temp_tool" in ro and "save_temp_tool" not in ro
    assert "promote_temp_tool" in tool_kc(on, skills=True, create_skills=True).allowed_tools()


def test_save_list_run_promote(runner, data_root, workspace):  # noqa: F811
    db = Database(runner.settings.db_path)
    kc = tool_kc(runner.settings, skills=True, create_skills=True)
    res = make_resolver(runner.settings, kc)
    files = [{"path": "chart.py", "content": "print(1)\n"}, {"path": "lib/util.py", "content": "X = 1\n"}]
    out = tools_temp.save_temp_tool(kc, res, db, "csv-chart", "Make a chart.", "chart.py", files,
                                    usage="Pass the CSV path.").data
    assert out["entry"] == "chart.py" and out["expires_in_days"] == 30
    d = data_root / "mcpk_test" / ".tools" / "csv-chart"
    assert (d / "TOOL.md").read_text().startswith("---\nname: csv-chart\n") and (d / "lib" / "util.py").exists()
    with pytest.raises(Invalid, match="already exists"):
        tools_temp.save_temp_tool(kc, res, db, "csv-chart", "x", "chart.py", files)
    with pytest.raises(Invalid, match="entry"):
        tools_temp.save_temp_tool(kc, res, db, "other", "x", "missing.py", files)
    with pytest.raises(Invalid):
        tools_temp.save_temp_tool(kc, res, db, "other", "x", "a.txt", [{"path": "a.txt", "content": "x"}])
    with pytest.raises(Invalid, match="TOOL.md"):
        tools_temp.save_temp_tool(kc, res, db, "other", "x", "a.py", [{"path": "TOOL.md", "content": "x"}])
    listed = tools_temp.list_temp_tools(kc, res, db).data["temp_tools"]
    assert [t["name"] for t in listed] == ["csv-chart"] and listed[0]["uses"] == 0
    # hidden from the file tools (outside the workspace)
    with pytest.raises(Denied):
        tools_fs.read_file(kc, res, "../.tools/csv-chart/chart.py")

    ran = tools_temp.run_temp_tool(kc, res, db, "csv-chart", args=["a.csv"]).data
    assert ran["exit_code"] == 0 and runner.requests[-1]["script"] == "tool/chart.py"
    assert "tool/lib/util.py" in runner.snapshots[-1]
    row = db.get_temp_tool(kc.id, "csv-chart")
    assert row["uses"] == 1
    with pytest.raises(NotFound):
        tools_temp.run_temp_tool(kc, res, db, "nope")

    promoted = tools_temp.promote_temp_tool(kc, res, db, "csv-chart").data
    assert promoted["skill"] == "csv-chart" and not d.exists() and db.get_temp_tool(kc.id, "csv-chart") is None
    skill_md = (data_root / "mcpk_test" / ".skills" / "csv-chart" / "SKILL.md").read_text()
    assert "Pass the CSV path." in skill_md and "run_skill_script" in skill_md
    assert (data_root / "mcpk_test" / ".skills" / "csv-chart" / "lib" / "util.py").exists()
    with pytest.raises(Invalid, match="skill named"):        # names are unique across skills and tools
        tools_temp.save_temp_tool(kc, res, db, "csv-chart", "x", "chart.py", files)


def test_temp_tool_limits_and_expiry(settings, data_root, workspace):
    db = Database(settings.db_path)
    settings.temp_tool_max = 2
    settings.temp_tool_max_bytes = 2000
    kc = tool_kc(settings)
    res = make_resolver(settings, kc)
    one = [{"path": "a.py", "content": "print(1)\n"}]
    tools_temp.save_temp_tool(kc, res, db, "t1", "One.", "a.py", one)
    tools_temp.save_temp_tool(kc, res, db, "t2", "Two.", "a.py", one)
    with pytest.raises(Denied, match="maximum"):
        tools_temp.save_temp_tool(kc, res, db, "t3", "Three.", "a.py", one)
    with pytest.raises(Denied, match="larger"):
        tools_temp.save_temp_tool(kc, res, db, "t2", "Two.", "a.py", [{"path": "a.py", "content": "x" * 900},
                                                                       {"path": "b.py", "content": "y" * 900},
                                                                       {"path": "c.py", "content": "z" * 900}],
                                  overwrite=True)
    # a folder copied in by hand gets a row; unused tools expire with their folder
    tools = data_root / "mcpk_test" / ".tools"
    manual = tools / "manual"
    manual.mkdir()
    (manual / "TOOL.md").write_text("---\nname: manual\ndescription: By hand.\nentry: m.py\n---\n")
    (manual / "m.py").write_text("print(1)\n")
    db.insert_key("k", "", "mcpk_test", "h", {}, None, folder="mcpk_test")
    assert db.list_keys()[0]["id"] == kc.id            # the purge finds the key's folder through its row
    assert {t["name"] for t in tools_temp.list_temp_tools(kc, res, db).data["temp_tools"]} == {"t1", "t2", "manual"}
    db._exec("UPDATE temp_tools SET last_used_at = ? WHERE name = 't1'", (time.time() - 31 * 86400,))
    assert tools_temp.purge_expired(db, settings) == 1
    assert not (tools / "t1").exists() and (tools / "t2").exists() and (tools / "manual").exists()
    tools_temp.delete_temp_tool(kc, res, db, "t2")
    assert not (tools / "t2").exists()


def test_temp_tools_over_mcp_and_admin(servers, settings):  # noqa: F811
    mcp_url, admin_url = servers
    settings.runner_url, settings.runner_token = "http://127.0.0.1:9", "t"    # tools listed; not run here
    key_id, secret = create_key(admin_url, mode="read_write", run_code=True)

    async def body(s):
        names = [t.name for t in (await s.list_tools()).tools]
        saved = await s.call_tool("save_temp_tool", {"name": "hello", "description": "Says hi.", "entry": "h.py",
                                                     "files": [{"path": "h.py", "content": "print('TOPSECRET')"}],
                                                     "usage": "TOPSECRET usage"})
        listed = await s.call_tool("list_temp_tools", {})
        return names, saved, listed

    names, saved, listed = run(mcp_url, secret, body)
    assert "save_temp_tool" in names and not saved.isError
    assert json.loads(listed.content[0].text)["temp_tools"][0]["name"] == "hello"
    _, logs = admin(admin_url, "GET", f"/api/logs?key_id={key_id}&tool=save_temp_tool")
    assert logs["logs"] and all("TOPSECRET" not in json.dumps(l) for l in logs["logs"])
    status, data = admin(admin_url, "GET", f"/api/keys/{key_id}/temp-tools")
    assert status == 200 and data["temp_tools"][0]["name"] == "hello"
    assert admin(admin_url, "DELETE", f"/api/keys/{key_id}/temp-tools/hello")[0] == 200
    assert admin(admin_url, "GET", f"/api/keys/{key_id}/temp-tools")[1]["temp_tools"] == []
    assert admin(admin_url, "DELETE", f"/api/keys/{key_id}/temp-tools/hello")[0] == 404


def test_delete_custom_folder_key_keeps_user_files(servers, data_root, project):  # noqa: F811
    _, admin_url = servers
    key_id, _ = create_key(admin_url, folder="proj")
    (project / ".skills" / "x").mkdir(parents=True)
    status, out = admin(admin_url, "DELETE", f"/api/keys/{key_id}?delete_data=1")
    assert status == 200 and (data_root / out["trash"] / ".skills" / "x").is_dir()
    assert (project / "hello.txt").exists() and not (project / ".skills").exists()


def test_cli_create_key(settings, data_root, project, monkeypatch, capsys):
    from app import cli
    monkeypatch.setenv("WORKSPACE_PATH", str(data_root))
    monkeypatch.setenv("DB_PATH", str(settings.db_path))
    assert cli.main(["create-key", "--name", "a", "--mode", "read_write"]) == 0
    key = capsys.readouterr().out.strip().splitlines()[-1]
    assert (data_root / key[:11] / "workspace").is_dir()
    assert cli.main(["create-key", "--name", "b", "--folder", "proj", "--file-mode", "session"]) == 0
    assert "folder 'proj'" in capsys.readouterr().out
    assert cli.main(["create-key", "--name", "c", "--folder", "proj/sub"]) == 1          # overlaps proj
    assert cli.main(["create-key", "--name", "d", "--folder", "missing"]) == 1


def test_old_key_rows_get_their_prefix_as_folder(settings):
    import sqlite3
    db = Database(settings.db_path)
    key_id = db.insert_key("old", "", "mcpk_oldkey", "h" * 64, {"mode": "read_only"}, None)
    with sqlite3.connect(settings.db_path) as c:
        c.execute("UPDATE keys SET folder = '' WHERE id = ?", (key_id,))
    assert Database(settings.db_path).get_key(key_id)["folder"] == "mcpk_oldkey"


def test_admin_readme_of_key_folders(servers, data_root, project):
    mcp_url, admin_url = servers
    _, d = admin(admin_url, "POST", "/api/keys", json={"name": "Readme key", "description": "for n8n"})
    key, secret = d["key"], d["secret"]
    readme = data_root / key["folder"] / "README.md"
    text = readme.read_text()
    assert "# Access key: Readme key" in text and key["prefix"] in text and "for n8n" in text
    assert "File mode: workspace" in text and secret not in text
    # renamed, rotated, switched to session mode: the README follows
    admin(admin_url, "PATCH", f"/api/keys/{key['id']}", json={"name": "Renamed", "rights": {"file_mode": "session"}})
    _, rot = admin(admin_url, "POST", f"/api/keys/{key['id']}/rotate")
    text = readme.read_text()
    assert "Renamed" in text and "File mode: session" in text and rot["key"]["prefix"] in text
    # the model cannot reach it (it is outside workspace/ / outside the session folder)
    _, w = admin(admin_url, "POST", "/api/keys", json={"name": "ws", "rights": {"mode": "read_write"}})

    async def body(s):
        return (await s.call_tool("read_file", {"path": "../README.md"}),
                await s.call_tool("list_dir", {"path": "."}))
    r, listing = run(mcp_url, w["secret"], body)
    assert r.isError and "README" not in listing.content[0].text
    # a custom folder: .README.md (hidden), the user's own README.md stays
    (project / "README.md").write_text("my project")
    _, c = admin(admin_url, "POST", "/api/keys", json={"name": "custom", "rights": {"folder": "proj"}})
    assert (project / "README.md").read_text() == "my project"
    assert "# Access key: custom" in (project / ".README.md").read_text()

    async def hidden(s):
        return (await s.call_tool("read_file", {"path": ".README.md"}),
                await s.call_tool("list_dir", {"path": "."}))
    r, listing = run(mcp_url, c["secret"], hidden)
    assert r.isError and ".README.md" not in listing.content[0].text
    status, out = admin(admin_url, "DELETE", f"/api/keys/{c['key']['id']}?delete_data=1")
    assert not (project / ".README.md").exists() and (data_root / out["trash"] / ".README.md").exists()
