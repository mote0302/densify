"""原片目录排序与桌面交互测试，仅用临时素材。"""

from pathlib import Path
from typing import Any

import pytest

from densify.core.errors import DensifyError, MediaError
from densify.media.probe import VideoInfo, capture_time
from densify.media.sources import Source, scan_directory


def test_time_priority_and_zone() -> None:
    stamp, tag, raw, assumed = capture_time(
        {"format": {"tags": {"creation_time": "2025-12-01T00:00:00Z"}}},
        {"tags": {"com.apple.quicktime.creationdate": "2026-08-02T13:00:00.125+0800"}},
    )
    assert stamp == capture_time({}, {"tags": {"creation_time": "2026-08-02T05:00:00.125Z"}})[0]
    assert tag == "com.apple.quicktime.creationdate" and raw.endswith("+0800") and not assumed
    assert capture_time({}, {"tags": {"creation_time": "2026-08-02T05:00:00"}})[3]
    assert capture_time({}, {"tags": {"creation_time": "invalid"}})[0] is None


def test_directory_filter_sort_duplicates_and_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def probe(path: Path) -> VideoInfo:
        if path.name == "bad.mp4":
            raise MediaError("损坏的文件")
        return VideoInfo(
            path,
            1200,
            120,
            80,
            24,
            False,
            path.stat().st_size,
            captured_ms=10000 if path.stem.startswith("clip") else None,
        )

    monkeypatch.setattr("densify.media.sources.probe_video", probe)
    for name in [
        "clip10.mp4",
        "clip2.MOV",
        "VID_20260802_095200.mov",
        "unknown.avi",
        "bad.mp4",
        ".temp.mp4",
        "other.txt",
    ]:
        (tmp_path / name).write_bytes(name.encode())
    (tmp_path / "copy.mp4").write_bytes(b"clip2.MOV")
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "nested.mov").write_bytes(b"nested")
    (tmp_path / "link.mp4").symlink_to(tmp_path / "clip2.MOV")
    rows = scan_directory(tmp_path)
    assert len(rows) == 6
    assert [Path(x.path).name for x in rows if x.included] == [
        "clip2.MOV",
        "clip10.mp4",
        "VID_20260802_095200.mov",
        "unknown.avi",
    ]
    assert rows[0].time_conflict and rows[1].time_conflict
    assert rows[2].uncertain and rows[2].time_source == "filename"
    assert next(x for x in rows if x.error).error == "损坏的文件"
    assert next(x for x in rows if x.duplicate_of).duplicate_of == "clip2.MOV"
    with pytest.raises(DensifyError, match="取消"):
        scan_directory(tmp_path, cancelled=lambda: True)


def test_dialog_edit_copy_and_restore(tmp_path: Path, qapp: Any) -> None:
    from PySide6.QtCore import Qt

    from densify.desktop.sources_dialog import SourcesDialog
    from densify.desktop.window import MainWindow

    items = [
        Source("a.mov", "a", 500, captured_ms=2000),
        Source("b.mov", "b", 700),
        Source("copy.mov", "a", 500, captured_ms=2000, duplicate_of="a.mov", included=False),
    ]
    dialog = SourcesDialog(tmp_path, items)
    dialog.table.setCurrentCell(1, 1)
    dialog.up.click()
    dialog.confirm.click()
    assert dialog.items[0].confirmed and dialog.items[0].path == "b.mov"
    assert items[0].path == "a.mov"
    dialog.sort.click()
    assert not any(x.confirmed for x in dialog.items)
    dialog.table.item(1, 0).setCheckState(Qt.CheckState.Checked)
    assert [x.path for x in dialog.items if x.included] == ["copy.mov", "b.mov"]
    for i in range(3):
        dialog.table.item(i, 0).setCheckState(Qt.CheckState.Unchecked)
    assert not dialog.ok.isEnabled()
    dialog.reject()
    dialog.deleteLater()
    window = MainWindow()
    window._set_sources(tmp_path, items)
    assert window.order_button.isEnabled() and "2 条" in window.source_summary.text()
    window.video_edit.setText(str(tmp_path / "other.mp4"))
    assert not window._sources and not window.order_button.isEnabled()
    window.close()
    window.deleteLater()


def test_directory_scanner_in_dialog(tmp_path: Path, qapp: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    from densify.desktop.sources_dialog import SourcesDialog

    (tmp_path / "demo.mp4").write_bytes(b"demo")
    monkeypatch.setattr("densify.media.sources.probe_video", lambda p: VideoInfo(p, 1000, 320, 240, 24, False, 4))
    monkeypatch.setattr("densify.desktop.sources_dialog.preview_bytes", lambda s: b"")
    dialog = SourcesDialog(tmp_path, [])
    loop = QEventLoop()
    assert dialog.scanner
    dialog.scanner.finished.connect(loop.quit)
    QTimer.singleShot(5000, loop.quit)
    loop.exec()
    assert dialog.scanner is None
    assert dialog.table.rowCount() == 1 and dialog.ok.isEnabled()
    assert dialog.table.item(0, 3).text() == "时间未知"
    dialog.reject()
    dialog.deleteLater()
