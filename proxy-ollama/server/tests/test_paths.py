import os

import pytest

from app.paths import Denied, Invalid, NotFound, Resolver, is_excluded, split_rel

EXCL = [".env", ".env.*", ".git", ".claude"]


def test_split_rel():
    assert split_rel(".") == []
    assert split_rel("a/./b//c") == ["a", "b", "c"]
    for bad in ["/etc/passwd", "C:/x", "~/x", "a/../b", ".."]:
        with pytest.raises(Denied):
            split_rel(bad)
    with pytest.raises(Invalid):
        split_rel("a\x00b")


def test_is_excluded_case_insensitive_and_glob():
    assert is_excluded(".ENV", EXCL)
    assert is_excluded(".env.local", EXCL)
    assert not is_excluded("env", EXCL)


def test_resolve_inside(workspace):
    r = Resolver(workspace, "", EXCL)
    assert r.resolve("hello.txt") == workspace.resolve() / "hello.txt"
    assert r.resolve(".") == r.root


def test_excluded_component_is_not_found(workspace):
    r = Resolver(workspace, "", EXCL)
    for p in [".env", ".git/config", "sub/.git", ".Git/config"]:
        with pytest.raises(NotFound):
            r.resolve(p)


def test_symlink_escape_denied(workspace):
    os.symlink(workspace.parent / "outside.txt", workspace / "link.txt")
    r = Resolver(workspace, "", EXCL)
    with pytest.raises(Denied):
        r.resolve("link.txt")
    r2 = Resolver(workspace, "", EXCL, follow_symlinks=True)
    with pytest.raises(Denied):
        r2.resolve("link.txt")


def test_symlink_to_excluded_inside(workspace):
    os.symlink(workspace / ".env", workspace / "innocent")
    r = Resolver(workspace, "", EXCL, follow_symlinks=True)
    with pytest.raises(NotFound):
        r.resolve("innocent")


def test_symlink_inside_followed_when_enabled(workspace):
    os.symlink(workspace / "hello.txt", workspace / "alias.txt")
    r = Resolver(workspace, "", EXCL, follow_symlinks=True)
    assert r.resolve("alias.txt").name == "hello.txt"


def test_subdir_root(workspace):
    r = Resolver(workspace, "sub", EXCL)
    assert r.resolve("inner.txt").read_text() == "inner\n"
    with pytest.raises(Denied):
        r.resolve("../hello.txt")


def test_subdir_must_exist_and_not_be_excluded(workspace):
    with pytest.raises(Denied):
        Resolver(workspace, "missing", EXCL)
    with pytest.raises(Denied):
        Resolver(workspace, ".git", EXCL)
