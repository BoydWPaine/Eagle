"""Config path selection for ``python -m eagle.dashboard``."""

from __future__ import annotations

from pathlib import Path

import pytest

from eagle.dashboard.__main__ import FIXTURE_CONFIG, resolve_config


def test_explicit_config_must_exist(tmp_path: Path) -> None:
    missing = tmp_path / "missing.yaml"
    with pytest.raises(SystemExit, match="not found"):
        resolve_config(str(missing))


def test_explicit_config_is_used(tmp_path: Path) -> None:
    config = tmp_path / "mine.yaml"
    config.write_text("storage: {}\n", encoding="utf-8")
    assert resolve_config(str(config)) == config


def test_missing_config_yaml_uses_bundled_demo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert resolve_config(None) == FIXTURE_CONFIG


def test_config_yaml_in_cwd_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    config = tmp_path / "config.yaml"
    config.write_text("storage: {}\n", encoding="utf-8")
    assert resolve_config(None) == config
