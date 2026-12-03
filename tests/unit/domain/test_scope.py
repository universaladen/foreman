import pytest

from foreman.domain.scope import path_in_scope


@pytest.mark.parametrize(
    ("entry", "path", "inside"),
    [
        ("app.py", "app.py", True),
        ("app.py", "app.pyc", False),
        ("app.py", "other/app.py", False),
        ("src/auth", "src/auth", True),
        ("src/auth", "src/auth/login.py", True),
        ("src/auth", "src/authentication.py", False),
        ("src/auth/", "src/auth/deep/login.py", True),
        ("src/auth/", "src/auth", False),
        ("src/*.py", "src/a.py", True),
        ("src/*.py", "src/sub/a.py", False),
        ("src/**/*.py", "src/a.py", True),
        ("src/**/*.py", "src/x/y/a.py", True),
        ("src/**/*.py", "lib/a.py", False),
        ("**/x.py", "x.py", True),
        ("**/x.py", "a/b/x.py", True),
        ("**/x.py", "a/prefix_x.py", False),
        ("**", "anything/at/all", True),
        ("docs/?.md", "docs/a.md", True),
        ("docs/?.md", "docs/ab.md", False),
        ("a[1].txt", "a[1].txt", True),
        ("a[1].txt", "a1.txt", False),
        ("a+b", "a+b", True),
        ("src", "SRC/a.py", False),
    ],
)
def test_scope_matching(entry: str, path: str, inside: bool) -> None:
    assert path_in_scope(path, (entry,)) is inside


def test_any_entry_may_match_and_empty_scope_matches_nothing() -> None:
    assert path_in_scope("b.txt", ("a.txt", "b.txt"))
    assert not path_in_scope("a.txt", ())
