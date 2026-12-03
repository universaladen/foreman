"""All credentials here are fabricated and assembled at runtime."""

import json
import time
from pathlib import Path

import pytest

from foreman.security.redaction import REDACTED, Redactor

BODY = "Ab1" * 14

FAKE_TOKENS = {
    "anthropic": "sk-ant-api03-" + BODY,
    "openai": "sk-proj-" + BODY,
    "generic": "sk-" + BODY,
    "google": "AIza" + BODY,
    "github": "ghp_" + BODY,
    "github_fine": "github_pat_" + BODY,
    "aws": "AKIA" + "ABCD1234EFGH5678",
    "slack": "xoxb-" + "1234567890-" + BODY,
    "jwt": "eyJ" + BODY + ".eyJ" + BODY + "." + BODY,
}


@pytest.fixture
def redactor() -> Redactor:
    return Redactor()


@pytest.mark.parametrize("token", FAKE_TOKENS.values(), ids=FAKE_TOKENS.keys())
def test_known_token_formats_are_removed(redactor: Redactor, token: str) -> None:
    result = redactor.redact_text(f"request failed using {token} today")
    assert token not in result
    assert result == f"request failed using {REDACTED} today"


@pytest.mark.parametrize(
    ("text", "secret"),
    [
        ("Authorization: Bearer abc123def456ghi", "abc123def456ghi"),
        ("authorization: Basic dXNlcjpodW50ZXIy", "dXNlcjpodW50ZXIy"),
        ("clone https://me:hunter2pass@github.com/x.git", "hunter2pass"),
        ("postgres://:hunter2pass@db:5432/app", "hunter2pass"),
        ("OPENAI_API_KEY=zzz111yyy222", "zzz111yyy222"),
        ("$env:ANTHROPIC_AUTH_TOKEN = 'zzz111yyy222'", "zzz111yyy222"),
        ('{"client_secret": "zzz 111 yyy"}', "zzz 111 yyy"),
        ('{"apiKey":"zzz111yyy222"}', "zzz111yyy222"),
        ("password: correct-horse", "correct-horse"),
        ("?access_token=zzz111yyy222&page=2", "zzz111yyy222"),
        ("SECRET_KEY=zzz111yyy222", "zzz111yyy222"),
        ("Set-Cookie: zzz111yyy222; Path=/", "zzz111yyy222"),
        # An escaped quote must not end the value early.
        ('{"password": "abc\\"zzz111yyy222"}', "zzz111yyy222"),
        # JSON that has itself been embedded in a string.
        ('body={\\"api_key\\": \\"zzz111yyy222\\"}', "zzz111yyy222"),
        # Output cut off before the closing quote.
        ('token="zzz111yyy222', "zzz111yyy222"),
        ("password='zzz111 yyy222", "yyy222"),
        ("tool --api-key zzz111yyy222 --verbose", "zzz111yyy222"),
        ('tool --auth-token "zzz111 yyy222"', "yyy222"),
    ],
)
def test_labelled_secrets_are_removed(redactor: Redactor, text: str, secret: str) -> None:
    result = redactor.redact_text(text)
    assert secret not in result
    assert REDACTED in result


def test_the_label_and_surrounding_text_remain(redactor: Redactor) -> None:
    assert redactor.redact_text("?access_token=zzz111&page=2") == f"?access_token={REDACTED}&page=2"
    assert redactor.redact_text("https://me:pw@host/path") == f"https://me:{REDACTED}@host/path"


def test_redaction_is_stable_when_repeated(redactor: Redactor) -> None:
    once = redactor.redact_text(f"token={FAKE_TOKENS['generic']} password='x y'")
    assert redactor.redact_text(once) == once


@pytest.mark.parametrize("complete", [True, False])
def test_private_keys_are_removed_even_if_truncated(redactor: Redactor, complete: bool) -> None:
    begin = "-----BEGIN RSA " + "PRIVATE KEY-----"
    end = "-----END RSA " + "PRIVATE KEY-----"
    block = f"{begin}\nMIIEowIBAAKCAQEA{BODY}\n" + (end if complete else "")
    result = redactor.redact_text(f"found:\n{block}")
    assert "MIIEow" not in result
    assert result == f"found:\n{REDACTED}"


@pytest.mark.parametrize(
    "text",
    [
        "input_tokens=1500 output_tokens: 20",
        "max_tokens = 4096",
        "task_3f9a2c finished with exit code 0",
        "see https://docs.example.com:8443/path",
        "the bearer of news",
        "basic authentication is disabled",
        "risk-assessment-for-the-whole-project",
        "claude --max-tokens 4096 --token --help",
    ],
)
def test_ordinary_text_is_untouched(redactor: Redactor, text: str) -> None:
    assert redactor.redact_text(text) == text


@pytest.mark.parametrize(
    "unit",
    [
        "x",
        "a.",
        "a-",
        " ",
        "eyJ",
        "eyJaaaaaa.",
        "sk-",
        "token",
        "token_",
        "token ",
        "password=",
        '"password": "',
        "\\",
        "://a:",
        "bearer ",
        "authorization ",
        "-----BEGIN ",
        "--a-",
        "--token ",
    ],
)
def test_long_hostile_text_is_processed_quickly(redactor: Redactor, unit: str) -> None:
    """Process output can be huge; a pattern that backtracks badly would hang Foreman."""
    size = 400_000
    for text in (unit * (size // len(unit)), "token" + unit * (size // len(unit))):
        started = time.perf_counter()
        redactor.redact_text(text)
        # Linear patterns take milliseconds; quadratic ones take minutes.
        assert time.perf_counter() - started < 2.0


def test_registered_secrets_are_removed_longest_first(redactor: Redactor) -> None:
    redactor.register_secret("opaque-value")
    redactor.register_secret("opaque-value-extended")
    result = redactor.redact_text("a opaque-value-extended b opaque-value c")
    assert result == f"a {REDACTED} b {REDACTED} c"


def test_short_registered_secret_is_refused(redactor: Redactor) -> None:
    with pytest.raises(ValueError, match="too short"):
        redactor.register_secret("abc")


def test_structures_are_redacted_by_key_and_by_content(redactor: Redactor) -> None:
    cleaned = redactor.redact_value(
        {
            "api_key": "anything-at-all",
            "headers": {"Authorization": "opaque", "Accept": "json"},
            "password": None,
            "input_tokens": 12,
            "items": [FAKE_TOKENS["github"], ("ok", 1.5, True)],
            "tags": {"a"},
        }
    )
    assert cleaned == {
        "api_key": REDACTED,
        "headers": {"Authorization": REDACTED, "Accept": "json"},
        "password": None,
        "input_tokens": 12,
        "items": [REDACTED, ["ok", 1.5, True]],
        "tags": ["a"],
    }


@pytest.mark.parametrize("key", ["secrets", "passwords", "cookies", "api_keys", "credentials"])
def test_plural_secret_keys_hide_their_whole_value(redactor: Redactor, key: str) -> None:
    assert redactor.redact_value({key: ["opaque"]}) == {key: REDACTED}


def test_secrets_used_as_keys_are_removed(redactor: Redactor) -> None:
    assert redactor.redact_value({FAKE_TOKENS["google"]: 1}) == {REDACTED: 1}


def test_other_objects_become_safe_json(redactor: Redactor) -> None:
    class Leaky:
        def __str__(self) -> str:
            return f"client with {FAKE_TOKENS['anthropic']}"

    class Broken:
        def __str__(self) -> str:
            raise RuntimeError("nope")

    cyclic: list[object] = []
    cyclic.append(cyclic)
    cleaned = redactor.redact_value([Leaky(), Broken(), b"raw", float("nan"), Path("a"), cyclic])
    text = json.dumps(cleaned, allow_nan=False)
    assert FAKE_TOKENS["anthropic"] not in text
    assert "<unprintable Broken>" in text
    assert "<3 bytes>" in text
    assert "<nested too deeply>" in text
