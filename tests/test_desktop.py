"""桌面端 smoke 测试（offscreen，不需要显示器）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

pytest.importorskip("PySide6")

from densify.desktop import config_io
from densify.desktop.settings_dialog import SettingsDialog
from densify.desktop.theme import (
    apply_theme,
    empty_preview_html,
    render_qa_report_html,
    wrap_preview_html,
)
from densify.desktop.window import MainWindow


def test_window_constructs_and_theme(qapp: Any) -> None:
    apply_theme(qapp)
    window = MainWindow()
    assert "Densify" in window.windowTitle()
    assert window.start_button.isEnabled()
    assert not window.resume_button.isEnabled()
    assert not window.cancel_button.isEnabled()
    assert window.sampling_combo.currentData() == "standard"
    assert window.style_preset_combo.currentData() == "auto"
    assert window.style_preset_combo.count() == 5

    window.style_edit.setText("https://mp.weixin.qq.com/s/example")
    assert not window.style_status_label.isHidden()
    assert "网页链接" in window.style_status_label.text()

    empty_html = empty_preview_html()
    assert "DENSIFY STUDIO" in empty_html
    wrapped = wrap_preview_html('<p>正文</p><img src="images/001.jpg" />', title="标题")
    assert 'width="540"' in wrapped
    assert "标题" in wrapped

    window.close()
    window.deleteLater()


def test_settings_dialog_navigation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, qapp: Any) -> None:
    del qapp
    monkeypatch.setattr(config_io, "HOME", tmp_path)
    monkeypatch.setattr(config_io, "CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setattr(config_io, "SECRETS_DIR", tmp_path / "secrets")

    dialog = SettingsDialog()
    assert dialog.nav_list.count() == 3
    assert dialog.pages.currentIndex() == 0
    dialog.nav_list.setCurrentRow(1)
    assert dialog.pages.currentIndex() == 1
    dialog.nav_list.setCurrentRow(2)
    assert dialog.pages.currentIndex() == 2
    dialog.close()
    dialog.deleteLater()


def test_config_roundtrip(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_io, "HOME", tmp_path)
    monkeypatch.setattr(config_io, "CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setattr(config_io, "SECRETS_DIR", tmp_path / "secrets")

    config_io.ensure_default()
    assert config_io.CONFIG_PATH.exists()
    raw = config_io.read_raw()
    assert raw["providers"]["llm"]["default"]["type"] == "openai_chat"

    path = config_io.write_secret("llm", "sk-test")
    assert path.exists()
    assert config_io.read_secret("llm") == "sk-test"
    assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_next_resume_stage_and_window_resume_button(tmp_path: Path, qapp: Any) -> None:
    from densify.pipeline.runner import STAGES, RunState, next_resume_stage

    apply_theme(qapp)
    empty_run = RunState(
        id="r0",
        project_id="p",
        project_root=tmp_path,
        source_path=tmp_path / "video.mp4",
        style_path=None,
        target_chars=2000,
        sampling="standard",
        status="failed",
        completed_stages=[],
    )
    assert next_resume_stage(empty_run) is None

    done_run = RunState(
        id="r2",
        project_id="p",
        project_root=tmp_path,
        source_path=tmp_path / "video.mp4",
        style_path=None,
        target_chars=2000,
        sampling="standard",
        status="succeeded",
        completed_stages=list(STAGES),
    )
    assert next_resume_stage(done_run) is None

    failed_run = RunState(
        id="r1",
        project_id="p",
        project_root=tmp_path,
        source_path=tmp_path / "video.mp4",
        style_path=None,
        target_chars=2000,
        sampling="standard",
        status="failed",
        completed_stages=["probe", "extract", "transcribe", "ocr", "vision", "fuse"],
    )
    assert next_resume_stage(failed_run) == "distill"

    window = MainWindow()
    assert not window.resume_button.isEnabled()
    window._update_resume_button(failed_run)
    assert window.resume_button.isEnabled()
    assert window.resume_button.text() == "从 distill 续跑"
    window._update_resume_button(done_run)
    assert not window.resume_button.isEnabled()
    assert window.resume_button.text() == "断点续跑"

    window.close()
    window.deleteLater()


def test_preview_toolbar_alignment_tabs_and_article_render(tmp_path: Path, qapp: Any) -> None:
    apply_theme(qapp)
    window = MainWindow()
    window.show()
    qapp.processEvents()

    assert window.qa_pill.height() == 32
    assert window.copy_html_button.height() == 32
    assert window.open_button.height() == 32
    assert window.copy_md_button.height() == 32

    assert "暂无 QA 质检报告" in render_qa_report_html(None)

    out_dir = tmp_path / "output"
    images_dir = out_dir / "images"
    images_dir.mkdir(parents=True)
    Image.new("RGB", (90, 38), color=(7, 193, 96)).save(out_dir / "cover.jpg", format="JPEG")
    Image.new("RGB", (80, 45), color=(50, 90, 140)).save(images_dir / "001.jpg", format="JPEG")

    html_path = out_dir / "article.html"
    html_path.write_text(
        '<section><h2>博物馆里的微缩宇宙</h2><p>展厅陈列了 12 件跨越千年的器物。</p>'
        '<img src="images/001.jpg" alt="展厅特写" /></section>',
        encoding="utf-8",
    )
    (out_dir / "article.md").write_text(
        "# 万物博物馆漫游记\n\n## 博物馆里的微缩宇宙\n\n展厅陈列了 12 件跨越千年的器物。\n",
        encoding="utf-8",
    )
    (out_dir / "manifest.json").write_text(
        json.dumps({"images": [{"path": "images/001.jpg", "frame_index": 12, "score": 0.91}]}, ensure_ascii=False),
        encoding="utf-8",
    )
    review_data = {
        "status": "needs_review",
        "coverage": {"high_importance_facts": 10, "covered": 8, "rate": 0.8},
        "density": {"chars": 1600, "facts": 12, "facts_per_1000_chars": 7.5, "chars_per_image": 1600.0},
        "issues": [{"code": "LOW_FACT_COVERAGE", "severity": "warning", "message": "高重要度事实覆盖率 80% < 90%"}],
        "warnings": ["第 3 节缺少近景字幕"],
        "images": [{"path": "images/001.jpg", "frame_index": 12, "score": 0.91, "low_confidence": False}],
        "frames": 120,
        "transcript_segments": 42,
        "vision_observations": 95,
        "ocr_blocks": 33,
    }
    (out_dir / "review.json").write_text(json.dumps(review_data, ensure_ascii=False), encoding="utf-8")

    window._render_article_preview(html_path, "万物博物馆漫游记")
    qapp.processEvents()

    assert window.article_meta_bar.isVisible()
    assert "含封面" in window.meta_stats_label.text()
    assert "事实覆盖 80%" in window.meta_stats_label.text()
    assert "cover.jpg" in window.preview.toHtml()
    assert window.copy_md_button.isEnabled()
    assert "万物博物馆漫游记" in window.markdown_view.toPlainText()
    assert "建议核对" in window.qa_pill.text()
    assert "QA 质检 · 2" in window.tab_qa_btn.text()

    # 分段标签切换与点击 QA 徽章跳至报告页
    window.tab_markdown_btn.click()
    assert window.preview_stack.currentIndex() == 1
    window.tab_preview_btn.click()
    assert window.preview_stack.currentIndex() == 0
    window.qa_pill.click()
    assert window.preview_stack.currentIndex() == 2
    assert window.tab_qa_btn.isChecked()

    qa_html = render_qa_report_html(review_data)
    assert "80%" in qa_html
    assert "LOW_FACT_COVERAGE" in qa_html
    detail = render_qa_report_html({"images": [{"score": None, "caption": "托着蜥蜴", "reason": "动作<清晰>"}]})
    events = render_qa_report_html({
        "event_coverage":{"rate":1,"total":1,"covered":1,"items":[{"summary":"托蜥蜴","covered":True}]},
        "coverage":{"rate":.5,"covered":1,"high_importance_facts":2},
        "omitted":[{"fact_id":"f2","claim":"<背景>","reason":"重复动作"}],
    })
    assert "入选事件覆盖率" in events and "原始核心事实覆盖率 50%" in events
    assert "重复动作" in events and "&lt;背景&gt;" in events
    assert "评分缺失" in detail and "托着蜥蜴" in detail and "动作&lt;清晰&gt;" in detail

    window.close()
    window.deleteLater()


def test_brief_card_template_clear_and_counter(qapp: Any) -> None:
    apply_theme(qapp)
    window = MainWindow()

    assert window.brief_edit.toPlainText() == ""
    assert "将辅助事实抽取" in window.brief_status_label.text()

    window.brief_template_button.click()
    assert "【视频背景】" in window.brief_edit.toPlainText()
    assert "已填写" in window.brief_status_label.text()

    window.brief_clear_button.click()
    assert window.brief_edit.toPlainText() == ""
    assert "已填写" not in window.brief_status_label.text()

    window.close()
    window.deleteLater()
