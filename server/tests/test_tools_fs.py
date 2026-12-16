import base64

import pytest

from app import tools_fs as fs
from app.paths import Denied, Invalid, NotFound
from conftest import make_kc, make_resolver


@pytest.fixture
def kc(settings):
    return make_kc(settings, mode="read_write")


@pytest.fixture
def res(settings, kc):
    return make_resolver(settings, kc)


def test_list_dir_hides_excluded(kc, res):
    names = [e["path"] for e in fs.list_dir(kc, res, ".").data["entries"]]
    assert "hello.txt" in names and "sub" in names
    assert ".env" not in names and ".git" not in names
    rec = [e["path"] for e in fs.list_dir(kc, res, ".", recursive=True).data["entries"]]
    assert "sub/inner.txt" in rec


def test_read_file_and_limits(kc, res, workspace):
    out = fs.read_file(kc, res, "hello.txt").data
    assert out["content"] == "hello world\n"
    (workspace / "big.txt").write_text("x" * 5000)
    out = fs.read_file(kc, res, "big.txt").data
    assert out["length"] == 1000 and out["truncated"]
    out = fs.read_file(kc, res, "big.txt", offset=4500).data
    assert out["length"] == 500 and not out["truncated"]


def test_read_binary_needs_base64(kc, res, workspace):
    (workspace / "b.bin").write_bytes(b"\xff\xfe\x00\x01")
    with pytest.raises(Invalid):
        fs.read_file(kc, res, "b.bin")
    out = fs.read_file(kc, res, "b.bin", encoding="base64").data
    assert base64.b64decode(out["content"]) == b"\xff\xfe\x00\x01"


def test_read_excluded_not_found(kc, res):
    with pytest.raises(NotFound):
        fs.read_file(kc, res, ".env")


def test_write_copy_rename_delete(kc, res, workspace):
    fs.write_file(kc, res, "new.txt", "abc")
    assert (workspace / "new.txt").read_text() == "abc"
    with pytest.raises(Invalid):
        fs.write_file(kc, res, "new.txt", "again")
    fs.write_file(kc, res, "new.txt", "again", overwrite=True)
    fs.copy_file(kc, res, "new.txt", "sub/copy.txt")
    assert (workspace / "sub" / "copy.txt").read_text() == "again"
    fs.rename_file(kc, res, "sub/copy.txt", "moved.txt")
    assert (workspace / "moved.txt").exists() and not (workspace / "sub" / "copy.txt").exists()
    fs.delete_file(kc, res, "moved.txt")
    assert not (workspace / "moved.txt").exists()
    assert not [p for p in workspace.iterdir() if p.name.startswith(".mcp-tmp-")]


def test_write_limits_and_targets(kc, res):
    with pytest.raises(Denied):
        fs.write_file(kc, res, "huge.txt", "x" * 2000)
    with pytest.raises(NotFound):
        fs.copy_file(kc, res, "hello.txt", "nodir/x.txt")
    with pytest.raises(NotFound):
        fs.write_file(kc, res, ".env", "x", overwrite=True)
    with pytest.raises(Invalid):
        fs.write_file(kc, res, "sub", "x", overwrite=True)


def test_write_file_creates_parents_and_rejects_dir_paths(kc, res, workspace):
    fs.write_file(kc, res, "new/deep/x.txt", "x")
    assert (workspace / "new" / "deep" / "x.txt").read_text() == "x"
    fs.write_file(kc, res, "new/y.txt", "y")
    for bad in ("Fuchs/", "new/", "new/deep\\"):
        with pytest.raises(Invalid):
            fs.write_file(kc, res, bad, ".")
    assert not (workspace / "Fuchs").exists()
    with pytest.raises(Invalid):
        fs.write_file(kc, res, "hello.txt/x.txt", "x")     # hello.txt is a file
    with pytest.raises(NotFound):
        fs.write_file(kc, res, "new/.env/x.txt", "x")      # excluded component
    assert not (workspace / "new" / ".env").exists()


def test_dirs(kc, res, workspace):
    fs.create_dir(kc, res, "a")
    fs.create_dir(kc, res, "x/y/z", parents=True)
    with pytest.raises(NotFound):
        fs.create_dir(kc, res, "p/q")
    fs.rename_dir(kc, res, "a", "b")
    assert (workspace / "b").is_dir()
    with pytest.raises(Invalid):
        fs.delete_dir(kc, res, "sub")  # not empty
    fs.delete_dir(kc, res, "b")
    with pytest.raises(Invalid):
        fs.rename_dir(kc, res, "x", "x/y/inside")
    with pytest.raises(Denied):
        fs.delete_dir(kc, res, ".")
    with pytest.raises(NotFound):
        fs.create_dir(kc, res, ".claude")


def test_rename_file_vs_dir(kc, res):
    with pytest.raises(Invalid):
        fs.rename_file(kc, res, "sub", "sub2")
    with pytest.raises(Invalid):
        fs.rename_dir(kc, res, "hello.txt", "h2")
