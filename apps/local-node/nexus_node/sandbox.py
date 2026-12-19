"""Path sandbox: every file operation stays inside a granted folder.

Rules, applied on the device no matter what the server sent:
  * paths are relative to a named root; absolute paths, drive letters, UNC paths, `~` and `..`
    components are refused before touching the filesystem;
  * the candidate is resolved with symlinks/junctions followed (os.path.realpath) and must still lie
    inside the root's own resolved path, so a link that points outside the folder is refused;
  * writes create new files only (O_CREAT | O_EXCL, never following a final symlink) inside an
    existing directory that itself resolves inside the root.
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
from dataclasses import dataclass

_DRIVE = re.compile(r"^[A-Za-z]:")
MAX_LIST = 500


class SandboxViolation(Exception):
    """The requested path is outside what this device allows."""


@dataclass(frozen=True)
class Root:
    name: str
    path: str
    writable: bool = False

    @property
    def real(self) -> str:
        return os.path.realpath(self.path)


def split_relative(rel: str) -> list[str]:
    if "\x00" in rel:
        raise SandboxViolation("Path contains a NUL byte")
    p = rel.replace("\\", "/").strip()
    if p.startswith("/") or p.startswith("~") or _DRIVE.match(p):
        raise SandboxViolation("Path must be relative to the granted folder")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if any(s == ".." for s in parts):
        raise SandboxViolation("Path must not contain '..'")
    for s in parts:
        if ":" in s:  # Windows alternate data streams / device paths
            raise SandboxViolation("Path components must not contain ':'")
    return parts


def _inside(base_real: str, candidate_real: str) -> bool:
    base = os.path.normcase(base_real)
    cand = os.path.normcase(candidate_real)
    try:
        return os.path.commonpath([base, cand]) == base
    except ValueError:  # different drives on Windows
        return False


def resolve(root: Root, rel: str) -> str:
    """Return the real path for `rel` inside `root`, or raise SandboxViolation."""
    base = root.real
    if not os.path.isdir(base):
        raise SandboxViolation(f"The granted folder '{root.name}' does not exist on this device")
    candidate = os.path.realpath(os.path.join(base, *split_relative(rel)))
    if not _inside(base, candidate):
        raise SandboxViolation("The path resolves outside the granted folder (symlink or junction escape)")
    return candidate


def display(root: Root, real: str) -> str:
    rel = os.path.relpath(real, root.real)
    return "" if rel == "." else rel.replace(os.sep, "/")


def list_dir(root: Root, rel: str) -> dict:
    target = resolve(root, rel)
    if not os.path.isdir(target):
        raise SandboxViolation("Not a folder")
    entries, truncated = [], False
    with os.scandir(target) as it:
        for i, e in enumerate(sorted(it, key=lambda e: e.name.lower())):
            if i >= MAX_LIST:
                truncated = True
                break
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                continue
            if e.is_symlink() or getattr(e, "is_junction", lambda: False)():
                kind, size = "other", None  # links are listed but never followed
            elif stat.S_ISDIR(st.st_mode):
                kind, size = "dir", None
            elif stat.S_ISREG(st.st_mode):
                kind, size = "file", st.st_size
            else:
                kind, size = "other", None
            entries.append({"name": e.name, "type": kind, "size": size})
    return {"path": display(root, target), "entries": entries, "truncated": truncated}


def read_text(root: Root, rel: str, max_bytes: int) -> dict:
    target = resolve(root, rel)
    if not os.path.isfile(target):
        raise SandboxViolation("Not a file")
    size = os.path.getsize(target)
    with open(target, "rb") as f:
        data = f.read(max_bytes)
    if b"\x00" in data[:8192]:
        raise SandboxViolation("This looks like a binary file; only text files can be read")
    return {"path": display(root, target), "content": data.decode("utf-8", errors="replace"), "size": size,
            "truncated": size > len(data), "sha256": hashlib.sha256(data).hexdigest()}


def create_file(root: Root, rel: str, content: str) -> dict:
    if not root.writable:
        raise SandboxViolation(f"The folder '{root.name}' is read-only on this device")
    parts = split_relative(rel)
    if not parts:
        raise SandboxViolation("A file name is required")
    parent = resolve(root, "/".join(parts[:-1]))
    if not os.path.isdir(parent):
        raise SandboxViolation("The parent folder does not exist")
    target = os.path.join(parent, parts[-1])
    if os.path.lexists(target):
        raise SandboxViolation("A file with that name already exists; NEXUS never overwrites files")
    data = content.encode("utf-8")
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(target, flags, 0o644)
    try:
        os.write(fd, data)
    finally:
        os.close(fd)
    if not _inside(root.real, os.path.realpath(target)):  # paranoia: re-verify after creation
        os.remove(target)
        raise SandboxViolation("The new file resolved outside the granted folder and was removed")
    return {"path": display(root, os.path.realpath(target)), "bytes_written": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}
