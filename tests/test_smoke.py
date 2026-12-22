"""M0 smoke 测试：导入、配置校验、CLI 与 API 骨架。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import densify
from densify.api.app import create_app
from densify.cli import app
from densify.core.config import Config, load_config
from densify.core.errors import ConfigError


def test_version() -> None:
    assert densify.__version__


def test_default_config_is_empty(tmp_path: Path) -> None:
    config = load_config(tmp_path, global_path=tmp_path / "missing.toml", env={})
    assert isinstance(config, Config)
    assert config.providers == {}
    assert config.selection.asr is None


def test_config_reads_project_file(tmp_path: Path) -> None:
    (tmp_path / "densify.toml").write_text(
        """
[app]
target_chars = 3000

[providers.asr.local]
type = "faster_whisper"
model = "large-v3"

[selection]
asr = "asr.local"
""",
        encoding="utf-8",
    )
    config = load_config(tmp_path, global_path=tmp_path / "missing.toml", env={})
    assert config.app.target_chars == 3000
    assert config.selected("asr") is not None


def test_config_rejects_bad_api_key_ref(tmp_path: Path) -> None:
    (tmp_path / "densify.toml").write_text(
        """
[providers.llm.default]
type = "openai_chat"
api_key_ref = "plain-text-key"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="api_key_ref"):
        load_config(tmp_path, global_path=tmp_path / "missing.toml", env={})


def test_config_rejects_unknown_selection(tmp_path: Path) -> None:
    (tmp_path / "densify.toml").write_text(
        """
[selection]
asr = "asr.ghost"
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="不存在"):
        load_config(tmp_path, global_path=tmp_path / "missing.toml", env={})


def test_cli_help() -> None:
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "providers" in result.stdout


def test_cli_providers_list_empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = CliRunner().invoke(app, ["providers", "list", "--config", str(tmp_path / "missing.toml")])
    assert result.exit_code == 0
    assert "（空）" in result.stdout


def test_api_health(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    client = TestClient(create_app())
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert client.get("/api/v1/version").json()["name"] == "densify"


def test_provider_types_registered() -> None:
    from densify.providers.factory import known_types

    types = known_types()
    assert "infer_json" in types["asr"]
    assert "xiaomi_audio" in types["asr"]
    assert "rapidocr" in types["ocr"]
    assert "openai_chat" in types["vlm"]
    assert "openai_chat" in types["llm"]


def test_face_selection_is_supported(tmp_path: Path) -> None:
    (tmp_path / "densify.toml").write_text(
        """
[providers.face.local]
type = "infer_json"
base_url = "http://127.0.0.1:9103"

[selection]
face = "face.local"
""",
        encoding="utf-8",
    )
    config = load_config(tmp_path, global_path=tmp_path / "missing.toml", env={})
    assert config.selection.face == "face.local"
    assert config.selected("face") is not None
