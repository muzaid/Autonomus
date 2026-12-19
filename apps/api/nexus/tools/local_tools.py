"""Tools that run on a paired local node, never on the server.

The gateway does not call a handler for these: after the policy gate allows a call (or a human
approves it) the gateway signs a job for an eligible node and parks the task until the node returns
a signed result. Paths are always *relative to a granted folder* ("root"); the server rejects
absolute paths and traversal here, and the node re-checks containment after resolving symlinks.
"""

from __future__ import annotations

import re
import uuid

from pydantic import BaseModel, Field, field_validator

from nexus.tools.base import ToolContext, ToolError

ROOT_NAME = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$"
_DRIVE = re.compile(r"^[A-Za-z]:")

CAPABILITIES: dict[str, str] = {
    "fs.list": "List files and folders inside a granted folder",
    "fs.read": "Read text files inside a granted folder",
    "fs.write": "Create new files inside a writable granted folder (never overwrites)",
    "code.run": "Run a Python snippet in a disposable, offline Docker sandbox",
}


def clean_relative_path(value: str) -> str:
    """Normalise a root-relative path or raise ValueError. Defence in depth: the node re-checks."""
    if "\x00" in value:
        raise ValueError("path contains a NUL byte")
    p = value.replace("\\", "/").strip()
    if p.startswith("/") or p.startswith("~") or _DRIVE.match(p):
        raise ValueError("path must be relative to the granted folder")
    parts = [s for s in p.split("/") if s not in ("", ".")]
    if any(s == ".." for s in parts):
        raise ValueError("path must not contain '..'")
    return "/".join(parts)


class _RootArgs(BaseModel):
    root: str = Field(pattern=ROOT_NAME, description="Name of a folder granted to the node, e.g. 'projects'")
    path: str = Field(default="", max_length=500, description="Path relative to that folder ('' = the folder itself)")
    node_id: uuid.UUID | None = Field(default=None, description="Optional: a specific node to use")

    @field_validator("path")
    @classmethod
    def _path(cls, v: str) -> str:
        return clean_relative_path(v)


class ListFilesInput(_RootArgs):
    pass


class FileEntry(BaseModel):
    name: str
    type: str  # file | dir | other
    size: int | None = None


class ListFilesOutput(BaseModel):
    path: str
    entries: list[FileEntry] = Field(max_length=500)
    truncated: bool = False


class ReadFileInput(_RootArgs):
    max_bytes: int = Field(default=100_000, ge=1, le=1_000_000)


class ReadFileOutput(BaseModel):
    path: str
    content: str = Field(max_length=1_000_000)
    size: int
    truncated: bool
    sha256: str


class WriteFileInput(_RootArgs):
    content: str = Field(max_length=1_000_000)

    @field_validator("path")
    @classmethod
    def _needs_file(cls, v: str) -> str:
        if not v:
            raise ValueError("a file name is required")
        return v


class WriteFileOutput(BaseModel):
    path: str
    bytes_written: int
    sha256: str


class RunCodeInput(BaseModel):
    code: str = Field(min_length=1, max_length=20_000, description="Python 3 source; runs offline with no host files")
    timeout_seconds: int = Field(default=20, ge=1, le=60)
    node_id: uuid.UUID | None = None


class RunCodeOutput(BaseModel):
    exit_code: int | None
    stdout: str = Field(max_length=100_000)
    stderr: str = Field(max_length=100_000)
    timed_out: bool
    sandbox: str


def runs_on_node(_ctx: ToolContext, _args: object) -> BaseModel:
    raise ToolError("This tool runs on a local node and is dispatched by the gateway")
