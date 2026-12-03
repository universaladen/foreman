"""File operations for models that Foreman drives.

Permission is decided before these run (see ``security.tool_policy``). They add
their own limits: results are bounded, searching is literal text (a model cannot
supply a pattern that stalls the program), and nothing outside the workspace or
likely to hold credentials is listed or searched.
"""

import os
from collections.abc import Iterator
from pathlib import Path

from foreman.security.tool_policy import is_secret_file

_MAX_FILE_BYTES = 2_000_000
_READ_LINES = 800
_RESULT_CHARACTERS = 30_000
_MAX_FOUND = 200
_MAX_MATCHES = 100
_MATCH_WIDTH = 300
_SKIPPED_FOLDERS = frozenset({".git", "node_modules", ".venv", "__pycache__"})


class FileToolError(Exception):
    """The operation cannot be done; the message is meant for the model."""


class FileTools:
    def __init__(self, workspace: Path) -> None:
        self._root = workspace.resolve()

    def _resolve(self, path: str) -> Path:
        given = Path(path)
        resolved = (given if given.is_absolute() else self._root / given).resolve()
        if not resolved.is_relative_to(self._root):
            raise FileToolError("that path is outside the workspace")
        return resolved

    def _name(self, path: Path) -> str:
        return path.relative_to(self._root).as_posix()

    def _text(self, path: Path) -> str:
        """The file's text with its original line endings."""
        if not path.is_file():
            raise FileToolError(f"no such file: {self._name(path)}")
        if path.stat().st_size > _MAX_FILE_BYTES:
            raise FileToolError("the file is too large to open")
        data = path.read_bytes()
        if b"\x00" in data:
            raise FileToolError("that is not a text file")
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            raise FileToolError("the file is not valid UTF-8 text") from None

    def read(self, file_path: str, offset: int = 1, limit: int = _READ_LINES) -> str:
        path = self._resolve(file_path)
        lines = self._text(path).replace("\r\n", "\n").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        first = max(offset, 1)
        chosen = lines[first - 1 : first - 1 + max(1, min(limit, _READ_LINES))]
        body = "\n".join(chosen)
        if len(body) > _RESULT_CHARACTERS:
            body = body[:_RESULT_CHARACTERS] + "\n[cut off: read a smaller part]"
        if not chosen:
            return f"{self._name(path)} has {len(lines)} lines; nothing at line {first}."
        last = first + len(chosen) - 1
        # No line numbers inside the text, so it can be quoted back exactly.
        return f"{self._name(path)}, lines {first}-{last} of {len(lines)}:\n{body}"

    def write(self, file_path: str, content: str) -> str:
        path = self._resolve(file_path)
        if path.is_dir():
            raise FileToolError("that is a folder")
        existed = path.is_file()
        if existed and b"\r\n" in path.read_bytes():
            content = content.replace("\r\n", "\n").replace("\n", "\r\n")
        data = content.encode("utf-8")
        if len(data) > _MAX_FILE_BYTES:
            raise FileToolError("the content is too large")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return f"{'Replaced' if existed else 'Created'} {self._name(path)}."

    def edit(
        self, file_path: str, old_string: str, new_string: str, replace_all: bool = False
    ) -> str:
        path = self._resolve(file_path)
        original = self._text(path)
        windows = "\r\n" in original
        body = original.replace("\r\n", "\n")
        old, new = old_string.replace("\r\n", "\n"), new_string.replace("\r\n", "\n")
        if not old:
            raise FileToolError("old_string must not be empty; use Write to create a file")
        if old == new:
            raise FileToolError("old_string and new_string are the same")
        found = body.count(old)
        if not found:
            raise FileToolError("old_string was not found; read the file and copy it exactly")
        if found > 1 and not replace_all:
            raise FileToolError(
                f"old_string appears {found} times; "
                "include more surrounding text or set replace_all"
            )
        body = body.replace(old, new, -1 if replace_all else 1)
        if windows:
            body = body.replace("\n", "\r\n")
        path.write_bytes(body.encode("utf-8"))
        return f"Edited {self._name(path)} ({found if replace_all else 1} replacement(s))."

    def _inside(self, path: Path) -> bool:
        resolved = path.resolve()
        if not resolved.is_relative_to(self._root):
            return False
        return not _SKIPPED_FOLDERS & {p.lower() for p in resolved.relative_to(self._root).parts}

    def _files(self, base: Path) -> Iterator[Path]:
        if base.is_file():
            yield base
            return
        for current, folders, names in os.walk(base):
            # Junctions are walked like folders, so each one is checked.
            folders[:] = sorted(n for n in folders if self._inside(Path(current) / n))
            for name in sorted(names):
                path = Path(current) / name
                if self._inside(path):
                    yield path

    def glob(self, pattern: str, path: str = ".") -> str:
        base = self._resolve(path)
        try:
            matches = (p for p in base.glob(pattern) if p.is_file() and self._inside(p))
            found = []
            for match in matches:
                found.append(self._name(match.resolve()))
                if len(found) > _MAX_FOUND:
                    break
        except (ValueError, NotImplementedError) as error:
            raise FileToolError(f"unusable pattern: {error}") from None
        if not found:
            return "No files match."
        more = "\n[more files not shown]" if len(found) > _MAX_FOUND else ""
        return "\n".join(sorted(found[:_MAX_FOUND])) + more

    def grep(self, pattern: str, path: str = ".") -> str:
        if not pattern:
            raise FileToolError("the search text must not be empty")
        base = self._resolve(path)
        if not base.exists():
            raise FileToolError("no such file or folder")
        matches: list[str] = []
        for file in self._files(base):
            if is_secret_file(file.name):
                continue
            try:
                body = self._text(file)
            except (FileToolError, OSError):
                continue
            for number, line in enumerate(body.splitlines(), start=1):
                if pattern in line:
                    matches.append(f"{self._name(file)}:{number}: {line.strip()[:_MATCH_WIDTH]}")
                    if len(matches) >= _MAX_MATCHES:
                        return "\n".join([*matches, "[more matches not shown]"])
        return "\n".join(matches) or "No matches."
