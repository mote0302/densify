"""FastAPI 接口测试：无导入期 HOME 写入、媒体类型与 selection 展示。"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from densify.core.config import Config
from densify.pipeline.runner import RunManager
from densify.store.projects import ProjectStore


def test_import_api_has_no_home_mkdir_side_effect(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_home = tmp_path / "isolated_home"
    monkeypatch.setenv("HOME", str(fake_home))

    from densify.api.app import create_app

    create_app(
        config=Config(),
        project_store=ProjectStore(tmp_path / "projects.json"),
    )
    assert not (fake_home / ".densify").exists()


def test_models_and_output_media_types(tmp_path: Path) -> None:
    from densify.api.app import create_app

    cfg = Config.model_validate(
        {
            "providers": {
                "asr": {"x": {"type": "xiaomi_audio"}},
                "ocr": {"r": {"type": "rapidocr"}},
                "llm": {"d": {"type": "openai_chat", "base_url": "https://example.test/v1", "model": "qwen3.8-flash"}},
            },
            "selection": {"asr": "asr.x", "ocr": "ocr.r", "llm": "llm.d"},
        }
    )
    mgr = RunManager()
    mgr.index_path = tmp_path / "run_index.json"
    proj_root = tmp_path / "proj"
    proj_root.mkdir()
    run = mgr.create(
        project_id="p1",
        project_root=proj_root,
        source_path=tmp_path / "v.mp4",
        style_path=None,
        target_chars=1500,
        sampling="fast",
    )
    img_dir = proj_root / "output" / "images"
    img_dir.mkdir(parents=True)
    (img_dir / "001.jpg").write_bytes(b"\xff\xd8\xff\xd9")

    client = TestClient(
        create_app(
            config=cfg,
            project_store=ProjectStore(tmp_path / "projects.json"),
            run_manager=mgr,
        )
    )
    models_resp = client.get("/api/v1/models")
    assert models_resp.status_code == 200
    body = models_resp.json()
    assert body["ocr"]["status"] == "configured"
    assert body["ocr"]["type"] == "rapidocr"
    assert body["vlm"]["status"] == "unconfigured"

    img_resp = client.get(f"/api/v1/runs/{run.id}/output/images/001.jpg")
    assert img_resp.status_code == 200
    assert img_resp.headers["content-type"].startswith("image/jpeg")

    traversal_resp = client.get(f"/api/v1/runs/{run.id}/output/%2e%2e/run.json")
    assert traversal_resp.status_code in {403, 404}
