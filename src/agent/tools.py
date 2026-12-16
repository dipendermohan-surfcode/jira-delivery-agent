"""The tools the author model is allowed to call.

Two rules make this safe enough to run unattended:
  1. Every path is resolved and must stay inside the workspace root.
  2. forbidden_paths are refused with a message, not silently skipped, so the
     model learns it must stop and ask rather than route around the rule.

edit_file takes an exact old_string and fails when it does not match byte for
byte. That is deliberate: a model writing diffs from memory gets whitespace and
line endings wrong, and the failure must be loud.
"""
from __future__ import annotations

import fnmatch
from pathlib import Path
from typing import Any

# Every tool result stays in the message history and is resent on every later
# call, so a generous read limit is paid for again and again. 12k characters is
# a large HTML page; bigger files come back truncated with a note.
MAX_READ_CHARS = 12_000


class ToolError(Exception):
    """Returned to the model as a tool result, not raised to the orchestrator."""


class ForbiddenPath(Exception):
    """Breach of policy. Stops the run."""


TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "list_files",
        "description": "List files and folders under a path in the site repo, relative to the repo root.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Relative path. Use '.' for the root."}},
            "required": ["path"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a UTF-8 text file from the site repo.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Create a new file or replace an existing one entirely. Use edit_file for small changes.",
        "input_schema": {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    },
    {
        "name": "edit_file",
        "description": (
            "Replace an exact string in a file. old_string must match the file byte for byte "
            "and appear exactly once, otherwise the edit fails and nothing changes."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "old_string": {"type": "string"},
                "new_string": {"type": "string"},
            },
            "required": ["path", "old_string", "new_string"],
        },
    },
    {
        "name": "finish",
        "description": (
            "Call when the implementation is complete and ready to verify. "
            "Summarise what changed and how it satisfies each acceptance criterion."
        ),
        "input_schema": {
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
    },
]


class ToolBox:
    def __init__(self, root: str | Path, forbidden: list[str] | None = None):
        self.root = Path(root).resolve()
        self.forbidden = forbidden or []
        self.touched: set[str] = set()
        self.finished_summary: str | None = None
        # Bumped on every successful write. Repeated reads only mean a loop
        # when nothing has changed between them.
        self.generation = 0

    # -- path safety -------------------------------------------------------

    def _resolve(self, raw: str) -> Path:
        candidate = (self.root / raw).resolve()
        try:
            rel = candidate.relative_to(self.root)
        except ValueError:
            raise ToolError(
                f"path {raw!r} resolves outside the repo. Stay inside the repo root."
            )
        rel_posix = rel.as_posix()
        for pattern in self.forbidden:
            if fnmatch.fnmatch(rel_posix, pattern) or rel_posix.startswith(pattern.rstrip("/*")):
                raise ForbiddenPath(
                    f"{rel_posix} matches forbidden path {pattern!r}. "
                    "This needs a human decision; the run stops here."
                )
        return candidate

    # -- dispatch ----------------------------------------------------------

    def dispatch(self, name: str, args: dict[str, Any]) -> str:
        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            raise ToolError(f"unknown tool {name!r}")
        return handler(**args)

    # -- tools -------------------------------------------------------------

    def _tool_list_files(self, path: str = ".") -> str:
        target = self._resolve(path)
        if not target.exists():
            raise ToolError(f"{path} does not exist")
        if target.is_file():
            return f"{path} (file, {target.stat().st_size} bytes)"
        entries = []
        for child in sorted(target.iterdir()):
            if child.name in {".git", "node_modules", "__pycache__"}:
                continue
            rel = child.relative_to(self.root).as_posix()
            entries.append(f"{rel}/" if child.is_dir() else f"{rel} ({child.stat().st_size} bytes)")
        return "\n".join(entries) if entries else "(empty)"

    def _tool_read_file(self, path: str) -> str:
        target = self._resolve(path)
        if not target.exists():
            raise ToolError(f"{path} does not exist")
        text = target.read_text(encoding="utf-8", errors="replace")
        if len(text) > MAX_READ_CHARS:
            return text[:MAX_READ_CHARS] + f"\n...[truncated, file is {len(text)} chars]"
        return text

    def _tool_write_file(self, path: str, content: str) -> str:
        target = self._resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        existed = target.exists()
        target.write_text(content, encoding="utf-8", newline="\n")
        self.touched.add(path)
        self.generation += 1
        verb = "overwrote" if existed else "created"
        return f"{verb} {path} ({len(content)} chars)"

    def _tool_edit_file(self, path: str, old_string: str, new_string: str) -> str:
        target = self._resolve(path)
        if not target.exists():
            raise ToolError(f"{path} does not exist")
        text = target.read_text(encoding="utf-8")
        count = text.count(old_string)
        if count == 0:
            raise ToolError(
                f"old_string not found in {path}. Read the file again and quote it exactly, "
                "including indentation."
            )
        if count > 1:
            raise ToolError(
                f"old_string appears {count} times in {path}. Include more surrounding text "
                "so it matches exactly once."
            )
        target.write_text(text.replace(old_string, new_string), encoding="utf-8", newline="\n")
        self.touched.add(path)
        self.generation += 1
        return f"edited {path}"

    def _tool_finish(self, summary: str) -> str:
        self.finished_summary = summary
        return "acknowledged"
