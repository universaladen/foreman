from pathlib import Path

import pytest

from foreman.config.paths import AppPaths
from foreman.config.settings import Settings, load_settings
from foreman.domain.errors import ConfigError
from foreman.domain.safety import AutonomyLevel


def test_default_data_root_is_under_local_app_data(tmp_path: Path) -> None:
    paths = AppPaths.resolve({"LOCALAPPDATA": str(tmp_path)})
    assert paths.root == tmp_path / "Foreman"
    assert paths.database == paths.root / "foreman.db"
    assert paths.config_file == paths.root / "config.toml"


def test_home_override_wins(tmp_path: Path) -> None:
    paths = AppPaths.resolve({"LOCALAPPDATA": "C:\\ignored", "FOREMAN_HOME": str(tmp_path)})
    assert paths.root == tmp_path


@pytest.mark.parametrize(
    "environ", [{}, {"FOREMAN_HOME": "relative"}, {"LOCALAPPDATA": "relative"}]
)
def test_unusable_environment_is_reported(environ: dict[str, str]) -> None:
    with pytest.raises(ConfigError):
        AppPaths.resolve(environ)


def test_resolve_reads_the_process_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("FOREMAN_HOME", str(tmp_path))
    assert AppPaths.resolve().root == tmp_path


def test_ensure_creates_directories_and_can_repeat(tmp_path: Path) -> None:
    paths = AppPaths(tmp_path / "data")
    paths.ensure()
    paths.ensure()
    assert paths.logs.is_dir()
    assert paths.worktrees.is_dir()


def test_ensure_reports_a_blocked_location(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("not a directory", encoding="utf-8")
    with pytest.raises(ConfigError, match="cannot create"):
        AppPaths(blocker).ensure()


def test_missing_file_gives_safe_defaults(tmp_path: Path) -> None:
    settings = load_settings(tmp_path / "config.toml")
    assert settings == Settings()
    assert settings.autonomy is AutonomyLevel.SEMI_AUTONOMOUS
    assert settings.limits.max_claude_sessions == 1


def write(tmp_path: Path, text: str, encoding: str = "utf-8") -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text, encoding=encoding)
    return path


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_settings_load_with_or_without_byte_order_mark(tmp_path: Path, encoding: str) -> None:
    path = write(
        tmp_path,
        'autonomy = "supervised"\n[limits]\nmax_parallel_runs = 4\n[logging]\nlevel = "DEBUG"\n',
        encoding,
    )
    settings = load_settings(path)
    assert settings.autonomy is AutonomyLevel.SUPERVISED
    assert settings.limits.max_parallel_runs == 4
    assert settings.logging.level.value == "DEBUG"


def test_autonomous_mode_is_refused_until_sandboxed(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="container sandbox"):
        load_settings(write(tmp_path, 'autonomy = "autonomous"\n'))


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("autonmy = 'supervised'\n", "autonmy"),
        ("[limits]\nmax_claude_sessions = 0\n", "max_claude_sessions"),
        ("[limits]\nmax_parallel_runs = 999\n", "max_parallel_runs"),
        ("[logging]\nlevel = 'LOUD'\n", "level"),
        ("autonomy = \n", "not valid TOML"),
    ],
)
def test_bad_settings_name_the_problem(tmp_path: Path, text: str, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        load_settings(write(tmp_path, text))


def test_error_message_does_not_echo_rejected_values(tmp_path: Path) -> None:
    path = write(tmp_path, 'api_key = "plain-looking-credential-value"\n')
    with pytest.raises(ConfigError) as caught:
        load_settings(path)
    assert "plain-looking-credential-value" not in str(caught.value)
    # The chained Pydantic error would print the input in a traceback.
    assert caught.value.__suppress_context__


def test_non_utf8_file_is_reported(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_bytes(b"\xff\xfe\x00bad")
    with pytest.raises(ConfigError, match="UTF-8"):
        load_settings(path)


def test_unreadable_path_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read"):
        load_settings(tmp_path)
