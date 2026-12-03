"""Does a changed file fall inside a task's declared scope?

An entry matches the path it names and everything beneath it. ``*`` and ``?``
stay within one folder; ``**`` crosses folders. Matching is case-sensitive so
that a differently-cased path is reported rather than assumed to be allowed.
"""

import re
from collections.abc import Iterable

_TOKENS = re.compile(r"\*\*/|\*\*|\*|\?|[^*?]+")
_WILDCARDS = {"**/": "(?:[^/]*/)*", "**": ".*", "*": "[^/]*", "?": "[^/]"}


def _pattern(entry: str) -> re.Pattern[str]:
    directory_only = entry.endswith("/")
    body = "".join(
        _WILDCARDS.get(token) or re.escape(token)
        for token in _TOKENS.findall(entry.removesuffix("/"))
    )
    suffix = "/.+" if directory_only else "(?:/.+)?"
    return re.compile(body + suffix, re.DOTALL)


def path_in_scope(path: str, scope: Iterable[str]) -> bool:
    """``path`` is project-relative with ``/`` separators, as git reports it."""
    return any(_pattern(entry).fullmatch(path) for entry in scope)
