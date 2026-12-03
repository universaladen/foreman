"""Write TOML. The standard library only reads it.

Enough for Foreman's own files: tables, arrays of tables, strings, numbers, booleans
and lists of those. ``None`` values are left out, since TOML has no null.
"""

import re
from collections.abc import Mapping, Sequence
from decimal import Decimal
from typing import Any

_BARE = re.compile(r"[A-Za-z0-9_-]+")
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def _string(value: str) -> str:
    out = []
    for char in value:
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04x}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def _key(name: str) -> str:
    return name if _BARE.fullmatch(name) else _string(name)


def _is_table(value: Any) -> bool:
    return isinstance(value, Mapping)


def _is_table_array(value: Any) -> bool:
    return (
        isinstance(value, Sequence)
        and not isinstance(value, str)
        and len(value) > 0
        and all(_is_table(item) for item in value)
    )


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, Decimal):
        text = format(value, "f")
        return text if "." in text else text + ".0"
    if isinstance(value, float):
        return repr(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, Sequence):
        return "[" + ", ".join(_scalar(item) for item in value) + "]"
    raise TypeError(f"cannot write {type(value).__name__} as TOML")


def _emit(path: tuple[str, ...], table: Mapping[str, Any], out: list[str]) -> None:
    for name, value in table.items():
        if value is None or _is_table(value) or _is_table_array(value):
            continue
        out.append(f"{_key(name)} = {_scalar(value)}")
    for name, value in table.items():
        header = ".".join(_key(part) for part in (*path, name))
        if _is_table(value):
            out.append("")
            out.append(f"[{header}]")
            _emit((*path, name), value, out)
        elif _is_table_array(value):
            for item in value:
                out.append("")
                out.append(f"[[{header}]]")
                _emit((*path, name), item, out)


def dumps(data: Mapping[str, Any]) -> str:
    """``data`` as TOML text."""
    out: list[str] = []
    _emit((), data, out)
    return "\n".join(out).lstrip("\n") + "\n"
