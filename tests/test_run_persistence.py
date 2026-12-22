"""run 状态落盘与重启恢复。"""

from __future__ import annotations

from pathlib import Path

from densify.pipeline.runner import RunManager


def _manager(tmp_path: Path) -> RunManager:
    manager = RunManager()
    manager.index_path = tmp_path / "run_index.json"
    return manager


def test_run_restores_from_disk(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    manager = _manager(tmp_path)
    run = manager.create(
        project_id="p1",
        project_root=root,
        source_path=Path("/tmp/video.mp4"),
        style_path=None,
        target_chars=1500,
        sampling="fast",
    )
    run.status = "succeeded"
    run.article = {"title": "标题"}
    manager._save(run)

    fresh = _manager(tmp_path)
    restored = fresh.get(run.id)
    assert restored is not None
    assert restored.project_id == "p1"
    assert restored.project_root == root
    assert restored.target_chars == 1500
    assert restored.sampling == "fast"
    assert restored.status == "succeeded"
    assert restored.article["title"] == "标题"


def test_interrupted_run_marked_failed(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    manager = _manager(tmp_path)
    run = manager.create(
        project_id="p1",
        project_root=root,
        source_path=Path("/tmp/video.mp4"),
        style_path=None,
        target_chars=2000,
        sampling="standard",
    )
    run.status = "running"
    manager._save(run)

    fresh = _manager(tmp_path)
    restored = fresh.get(run.id)
    assert restored is not None
    assert restored.status == "failed"
    assert restored.error is not None
    assert "中断" in restored.error


def test_list_restores_indexed_runs(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    manager = _manager(tmp_path)
    first = manager.create(
        project_id="p1",
        project_root=root,
        source_path=Path("/tmp/a.mp4"),
        style_path=None,
        target_chars=2000,
        sampling="standard",
    )

    fresh = _manager(tmp_path)
    items = fresh.list("p1")
    assert [item.id for item in items] == [first.id]
