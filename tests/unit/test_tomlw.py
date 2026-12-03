import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from foreman.config.settings import (
    LimitSettings,
    MemorySettings,
    PriceSettings,
    ProviderSettings,
    RoutingSettings,
    Settings,
    load_settings,
    save_settings,
)
from foreman.config.tomlw import dumps
from foreman.domain.errors import ConfigError


def round_trip(data: dict[str, Any]) -> dict[str, Any]:
    return tomllib.loads(dumps(data))


def test_scalars_lists_and_tables_survive() -> None:
    data = {
        "name": "foreman",
        "count": 3,
        "ratio": 0.25,
        "on": True,
        "off": False,
        "tags": ["a", "b"],
        "empty": [],
        "limits": {"max": 2, "deeper": {"flag": True}},
    }
    assert round_trip(data) == data


def test_none_is_left_out() -> None:
    assert round_trip({"kept": 1, "dropped": None, "t": {"x": None}}) == {"kept": 1, "t": {}}


def test_arrays_of_tables_survive() -> None:
    data = {
        "model_preferences": [
            {"backend_id": "ollama", "model": "qwen3.5:4b"},
            {"backend_id": "claude-code"},
        ],
        "limits": {"max_turns": 5},
    }
    assert round_trip(data) == data


@pytest.mark.parametrize(
    "text",
    [
        'He said "hi"',
        "back\\slash",
        "line one\nline two\r\nthree",
        "tab\there",
        "bell\x07 and delete\x7f",
        "unicode: é ü 日本語",
        "",
        "ends with backslash\\",
    ],
)
def test_awkward_strings_survive(text: str) -> None:
    assert round_trip({"value": text, "list": [text]}) == {"value": text, "list": [text]}


def test_keys_that_are_not_bare_are_quoted() -> None:
    data = {"prices": {"deepseek:model-1": {"input": 1}}, "odd key": 1, 'q"uote': 2}
    assert round_trip(data) == data


def test_decimals_are_written_as_numbers() -> None:
    text = dumps({"price": Decimal("0.30"), "whole": Decimal("2")})
    assert "price = 0.30" in text and "whole = 2.0" in text
    assert tomllib.loads(text) == {"price": 0.3, "whole": 2.0}


def test_unsupported_values_are_refused() -> None:
    with pytest.raises(TypeError, match="object"):
        dumps({"bad": object()})


# Settings


RICH = Settings(
    limits=LimitSettings(max_parallel_runs=4, task_max_attempts=5),
    memory=MemorySettings(enabled=False, budget_chars=2000),
    routing=RoutingSettings(
        default=("ollama:qwen3.5:4b", "claude-code"),
        agents={"research": ("ollama:llama3.2",)},
    ),
    providers={
        "lab": ProviderSettings(type="openai-compatible", base_url="http://localhost:8000/v1")
    },
    prices={
        "deepseek:chat": PriceSettings(input_per_million=Decimal("0.27"), output_per_million=1)
    },
)


def test_saved_settings_load_back_the_same(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save_settings(path, RICH)
    assert load_settings(path) == RICH


def test_only_changes_from_the_defaults_are_written(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save_settings(path, Settings())
    assert path.read_text(encoding="utf-8").strip() == ""
    save_settings(path, Settings(limits=LimitSettings(max_parallel_runs=3)))
    assert tomllib.loads(path.read_text(encoding="utf-8")) == {"limits": {"max_parallel_runs": 3}}


def test_the_previous_file_is_kept_as_a_backup(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text("# my careful notes\n[limits]\nmax_parallel_runs = 7\n", encoding="utf-8")
    save_settings(path, Settings(memory=MemorySettings(enabled=False)))
    backup = tmp_path / "config.toml.bak"
    assert "my careful notes" in backup.read_text(encoding="utf-8")
    assert load_settings(path).memory.enabled is False


def test_an_unwritable_destination_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot write"):
        save_settings(tmp_path / "missing-folder" / "config.toml", Settings())
