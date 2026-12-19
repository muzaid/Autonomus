"""Path-sandbox tests: traversal, absolute paths, symlink/junction escapes, create-only writes."""

import os
import subprocess
import sys

import pytest

from nexus_node import sandbox
from nexus_node.sandbox import Root, SandboxViolation


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "shared"
    (root / "docs").mkdir(parents=True)
    (root / "docs" / "a.txt").write_text("hello", encoding="utf-8")
    outside = tmp_path / "secret"
    outside.mkdir()
    (outside / "keys.txt").write_text("TOP SECRET", encoding="utf-8")
    return root, outside


@pytest.mark.parametrize("bad", ["../secret/keys.txt", "docs/../../secret/keys.txt", "/etc/passwd", "C:/Windows/win.ini",
                                 "c:\\Windows", "\\\\server\\share\\x", "~/x", "docs/a.txt:stream", "a\x00b"])
def test_traversal_and_absolute_paths_are_refused(tree, bad):
    root, _ = tree
    with pytest.raises(SandboxViolation):
        sandbox.read_text(Root("shared", str(root)), bad, 1000)


def test_reads_and_lists_inside_the_root(tree):
    root, _ = tree
    r = Root("shared", str(root))
    assert sandbox.read_text(r, "docs/a.txt", 1000)["content"] == "hello"
    assert sandbox.read_text(r, "docs\\a.txt", 3) == {**sandbox.read_text(r, "docs/a.txt", 3), "truncated": True}
    listing = sandbox.list_dir(r, "")
    assert listing["entries"] == [{"name": "docs", "type": "dir", "size": None}]


def _link(link, target, is_dir=True):
    try:
        os.symlink(target, link, target_is_directory=is_dir)
        return True
    except (OSError, NotImplementedError):
        if sys.platform == "win32" and is_dir:  # junctions need no special privilege on Windows
            res = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True)
            return res.returncode == 0
        return False


def test_symlink_or_junction_escape_is_refused(tree):
    root, outside = tree
    if not _link(root / "escape", outside):
        pytest.skip("cannot create a directory link on this system")
    r = Root("shared", str(root))
    with pytest.raises(SandboxViolation, match="outside"):
        sandbox.read_text(r, "escape/keys.txt", 1000)
    with pytest.raises(SandboxViolation, match="outside"):
        sandbox.list_dir(r, "escape")
    with pytest.raises(SandboxViolation, match="outside"):
        sandbox.create_file(Root("shared", str(root), writable=True), "escape/new.txt", "x")
    # The link itself is listed, but never followed
    assert {"name": "escape", "type": "other", "size": None} in sandbox.list_dir(r, "")["entries"]


def test_writes_are_create_only_and_need_a_writable_root(tree):
    root, _ = tree
    with pytest.raises(SandboxViolation, match="read-only"):
        sandbox.create_file(Root("shared", str(root)), "docs/new.txt", "x")
    rw = Root("shared", str(root), writable=True)
    out = sandbox.create_file(rw, "docs/new.txt", "fresh")
    assert out["path"] == "docs/new.txt" and out["bytes_written"] == 5
    with pytest.raises(SandboxViolation, match="never overwrites"):
        sandbox.create_file(rw, "docs/new.txt", "again")
    with pytest.raises(SandboxViolation, match="parent folder"):
        sandbox.create_file(rw, "missing/new.txt", "x")
    assert (root / "docs" / "new.txt").read_text(encoding="utf-8") == "fresh"


def test_binary_files_are_not_read(tree):
    root, _ = tree
    (root / "bin.dat").write_bytes(b"\x00\x01\x02")
    with pytest.raises(SandboxViolation, match="binary"):
        sandbox.read_text(Root("shared", str(root)), "bin.dat", 100)


def test_docker_sandbox_command_is_locked_down():
    from nexus_node.code_runner import docker_command

    cmd = " ".join(docker_command("n", "python:3.12-alpine"))
    for flag in ("--network none", "--read-only", "--cap-drop ALL", "no-new-privileges", "--pids-limit 64",
                 "--memory 256m", "--user 65534:65534", "--rm"):
        assert flag in cmd
    assert "-v " not in cmd and "--volume" not in cmd and "--mount" not in cmd
