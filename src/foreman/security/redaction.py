"""Remove credentials from text before it is logged or stored.

This is a safety net, not a guarantee: a secret in an unrecognised format that
was never registered will pass through. Code must still avoid logging secrets.
"""

import math
import re
import threading
from collections.abc import Mapping

REDACTED = "[REDACTED]"

_MAX_DEPTH = 8
_MIN_REGISTERED_LENGTH = 6

# A name that holds a secret. The final lookahead keeps usage counters such as
# "input_tokens" readable.
_SECRET_NAME = (
    r"(?:api[_-]?key|secret[_-]?key|access[_-]?key|private[_-]?key"  # noqa: S105 - pattern
    r"|secret|token|password|passwd|cookie)(?![A-Za-z])"
)

_TOKEN_PATTERNS: tuple[re.Pattern[str], ...] = tuple(
    re.compile(pattern, flags)
    for pattern, flags in (
        # PEM private keys, including ones cut off before the END line.
        (
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
            re.DOTALL,
        ),
        # "sk-" keys: Anthropic, OpenAI, DeepSeek, Moonshot, DashScope and others.
        (r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{16,}", 0),
        (r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{30,}", 0),  # Google
        (r"(?<![A-Za-z0-9])gh[pousr]_[A-Za-z0-9]{20,}", 0),  # GitHub
        (r"(?<![A-Za-z0-9])github_pat_[A-Za-z0-9_]{20,}", 0),
        (r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![0-9A-Z])", 0),  # AWS key id
        (r"(?<![A-Za-z0-9])xox[abprs]-[A-Za-z0-9-]{10,}", 0),  # Slack
        # JWT. The lookbehind stops a long encoded run being rescanned from inside.
        (r"(?<![A-Za-z0-9_-])eyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*", 0),
    )
)

# Patterns that keep their first group (the label) and drop the rest.
_LABELLED_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(\bbearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE),
    re.compile(r"(\bauthorization[\"']?\s*[:=]\s*[\"']?basic\s+)[A-Za-z0-9+/=]{6,}", re.IGNORECASE),
    # Credentials inside a URL: scheme://user:password@host
    re.compile(r"(://[^/\s:@]*:)[^/\s@]+(?=@)"),
    # Command-line options followed by a space: --api-key VALUE
    re.compile(
        r"((?<![A-Za-z0-9-])--(?:[a-z0-9]{1,32}-){0,4}(?:api-?key|token|password|secret)[ \t]+)"
        r"(?!-|\[REDACTED\])(?:\"[^\"\r\n]*\"|'[^'\r\n]*'|[^\s\"']+)",
        re.IGNORECASE,
    ),
    # name=value and name: value; quoted, unterminated, escaped or bare.
    re.compile(
        # Begins at the keyword itself: a leading wildcard would take quadratic time.
        r"(" + _SECRET_NAME + r"[A-Za-z0-9_-]{0,64}(?:\\{0,4}[\"'])?"
        r"\s*[:=]\s*(?:\\{1,4}[\"'])?)"
        r"(?!\[REDACTED\])"
        r"(?:\"(?:\\.|[^\"\\\r\n])*\"|'(?:\\.|[^'\\\r\n])*'"
        r"|[\"'][^\"'\r\n]+"
        r"|[^\s,;&\"'(){}\[\]]+)",
        re.IGNORECASE,
    ),
)

# For judging code in a change, the labelled patterns above are far too eager
# ("token = request.token" would count). These need a literal value written into the file.
_LITERAL_SECRET = re.compile(
    _SECRET_NAME + r"[A-Za-z0-9_-]{0,64}[\"']?\s*[:=]\s*[\"']([^\"'\r\n]{6,200})[\"']",
    re.IGNORECASE,
)
_LITERAL_BEARER = re.compile(r"\bbearer\s+[A-Za-z0-9._~+/=-]{20,}", re.IGNORECASE)
_URL_PASSWORD = re.compile(r"://[^/\s:@\"']{1,200}:([^/\s@\"']{1,200})@")
_PLACEHOLDER = re.compile(r"[{}<>$% ]|^(?:your|xxx|\.\.\.|\*\*\*)", re.IGNORECASE)
_LABEL_WORDS = frozenset({"password", "passwd", "secret", "token", "api_key", "apikey", "cookie"})

# Dictionary keys that hide their whole value. Plurals are safe to include here,
# except "tokens", which counts usage.
_SECRET_KEY = re.compile(
    _SECRET_NAME + r"|api[_-]?keys|secrets|passwords|cookies|authorization|credential",
    re.IGNORECASE,
)


class Redactor:
    """Redacts known secret formats, plus exact values registered at runtime."""

    def __init__(self) -> None:
        self._known: tuple[str, ...] = ()
        self._lock = threading.Lock()

    def register_secret(self, value: str) -> None:
        """Always hide ``value``. Call this whenever a credential is loaded."""
        if len(value) < _MIN_REGISTERED_LENGTH:
            raise ValueError("secret is too short to redact without mangling ordinary text")
        with self._lock:
            # Longest first, so a secret containing another is removed whole.
            self._known = tuple(sorted({*self._known, value}, key=len, reverse=True))

    def redact_text(self, text: str) -> str:
        for secret in self._known:
            text = text.replace(secret, REDACTED)
        for pattern in _TOKEN_PATTERNS:
            text = pattern.sub(REDACTED, text)
        for pattern in _LABELLED_PATTERNS:
            text = pattern.sub(rf"\g<1>{REDACTED}", text)
        return text

    def holds_secret(self, code: str) -> bool:
        """Does this code appear to have a credential written into it?

        Stricter than redaction, so that ordinary code is not reported. Like all of this
        module it is a safety net: an unusual format will not be noticed.
        """
        if any(secret in code for secret in self._known):
            return True
        if any(pattern.search(code) for pattern in _TOKEN_PATTERNS) or _LITERAL_BEARER.search(code):
            return True
        for pattern in (_LITERAL_SECRET, _URL_PASSWORD):
            for match in pattern.finditer(code):
                value = match.group(1)
                if value.lower() not in _LABEL_WORDS and not _PLACEHOLDER.search(value):
                    return True
        return False

    def redact_value(self, value: object, _depth: int = 0) -> object:
        """Return a redacted, JSON-serialisable copy of ``value``."""
        if value is None or isinstance(value, bool | int):
            return value
        if isinstance(value, float):
            return value if math.isfinite(value) else str(value)
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, bytes | bytearray):
            return f"<{len(value)} bytes>"
        if _depth >= _MAX_DEPTH:
            return "<nested too deeply>"
        if isinstance(value, Mapping):
            result: dict[str, object] = {}
            for key, item in value.items():
                name = self.redact_text(_safe_str(key))
                if _SECRET_KEY.search(name) and item is not None:
                    result[name] = REDACTED
                else:
                    result[name] = self.redact_value(item, _depth + 1)
            return result
        if isinstance(value, list | tuple | set | frozenset):
            return [self.redact_value(item, _depth + 1) for item in value]
        return self.redact_text(_safe_str(value))


def _safe_str(value: object) -> str:
    try:
        return str(value)
    except Exception:
        # A broken __str__ must not crash logging or expose the object.
        return f"<unprintable {type(value).__name__}>"
