"""桌面端统一视觉设计系统（浅色编辑工作室风格 + 微信绿主色）。"""

from __future__ import annotations

import html
import re
import sys
from pathlib import Path
from typing import Any

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

APP_QSS = """
QMainWindow, QDialog {
    background-color: #F5F6F8;
    color: #111827;
}

QWidget {
    color: #111827;
    font-size: 13px;
}

QFrame#topBar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E5E7EB;
}

QFrame#card, QFrame#previewCard {
    background-color: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 12px;
}

QFrame#subCard {
    background-color: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 10px;
}

QFrame#sidebar {
    background-color: #F9FAFB;
    border-right: 1px solid #E5E7EB;
}

QFrame#dialogFooter {
    background-color: #F9FAFB;
    border-top: 1px solid #E5E7EB;
}

QFrame#previewToolbar {
    background-color: #FFFFFF;
    border-bottom: 1px solid #E5E7EB;
    border-top-left-radius: 12px;
    border-top-right-radius: 12px;
}

QFrame#articleMetaBar {
    background-color: #F9FAFB;
    border-bottom: 1px solid #E5E7EB;
}

QFrame#segmentedBar {
    background-color: #F3F4F6;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
}

QPushButton#segmentBtn {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 0 12px;
    min-height: 24px;
    max-height: 24px;
    font-size: 12px;
    font-weight: 500;
    color: #4B5563;
}

QPushButton#segmentBtn:hover {
    color: #111827;
}

QPushButton#segmentBtn:checked {
    background-color: #FFFFFF;
    border: 1px solid #E5E7EB;
    color: #111827;
    font-weight: 600;
}

QLabel#brandTitle {
    font-size: 17px;
    font-weight: 700;
    color: #111827;
}

QLabel#brandSub {
    font-size: 12px;
    color: #6B7280;
}

QLabel#cardTitle {
    font-size: 14px;
    font-weight: 600;
    color: #111827;
}

QLabel#fieldLabel {
    font-size: 12px;
    font-weight: 600;
    color: #374151;
}

QLabel#hintLabel {
    font-size: 12px;
    color: #6B7280;
}

QLabel#pageTitle {
    font-size: 18px;
    font-weight: 700;
    color: #111827;
}

QLabel#statusLabel {
    font-size: 12px;
    color: #4B5563;
}

QPushButton#pillOk, QLabel#pillOk {
    background-color: #ECFDF5;
    color: #047857;
    border: 1px solid #A7F3D0;
    border-radius: 8px;
    padding: 0 12px;
    min-height: 30px;
    max-height: 30px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#pillOk:hover {
    background-color: #D1FAE5;
    border-color: #6EE7B7;
}

QPushButton#pillWarn, QLabel#pillWarn {
    background-color: #FFFBEB;
    color: #B45309;
    border: 1px solid #FDE68A;
    border-radius: 8px;
    padding: 0 12px;
    min-height: 30px;
    max-height: 30px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#pillWarn:hover {
    background-color: #FEF3C7;
    border-color: #FCD34D;
}

QPushButton#pillErr, QLabel#pillErr {
    background-color: #FEF2F2;
    color: #B91C1C;
    border: 1px solid #FECACA;
    border-radius: 8px;
    padding: 0 12px;
    min-height: 30px;
    max-height: 30px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#pillErr:hover {
    background-color: #FEE2E2;
    border-color: #FCA5A5;
}

QPushButton#pillMuted, QLabel#pillMuted {
    background-color: #F3F4F6;
    color: #4B5563;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    padding: 0 12px;
    min-height: 30px;
    max-height: 30px;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#pillMuted:hover {
    background-color: #E5E7EB;
    color: #1F2937;
}

QPushButton#toolbarSecondaryBtn {
    background-color: #FFFFFF;
    border: 1px solid #D1D5DB;
    border-radius: 8px;
    padding: 0 12px;
    min-height: 30px;
    max-height: 30px;
    font-size: 12px;
    font-weight: 500;
    color: #1F2937;
}

QPushButton#toolbarSecondaryBtn:hover:enabled {
    background-color: #F9FAFB;
    border-color: #9CA3AF;
}

QPushButton#toolbarSecondaryBtn:disabled {
    background-color: #F3F4F6;
    border-color: #E5E7EB;
    color: #9CA3AF;
}

QPushButton#toolbarPrimaryBtn {
    background-color: #07C160;
    border: 1px solid #07C160;
    border-radius: 8px;
    padding: 0 14px;
    min-height: 30px;
    max-height: 30px;
    font-size: 12px;
    font-weight: 600;
    color: #FFFFFF;
}

QPushButton#toolbarPrimaryBtn:hover:enabled {
    background-color: #06AD56;
    border-color: #06AD56;
}

QPushButton#toolbarPrimaryBtn:disabled {
    background-color: #A7E3C3;
    border-color: #A7E3C3;
    color: #FFFFFF;
}

QLineEdit, QComboBox, QSpinBox {
    background-color: #F9FAFB;
    border: 1px solid #D1D5DB;
    border-radius: 8px;
    padding: 0 10px;
    min-height: 34px;
    color: #111827;
    selection-background-color: #07C160;
    selection-color: #FFFFFF;
}

QLineEdit:focus, QComboBox:focus, QSpinBox:focus {
    background-color: #FFFFFF;
    border: 1.5px solid #07C160;
}

QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    background-color: #F3F4F6;
    color: #9CA3AF;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #FFFFFF;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    selection-background-color: #ECFDF5;
    selection-color: #047857;
    padding: 4px;
}

QPushButton {
    background-color: #FFFFFF;
    border: 1px solid #D1D5DB;
    border-radius: 8px;
    padding: 6px 14px;
    min-height: 22px;
    font-weight: 500;
    color: #1F2937;
}

QPushButton:hover {
    background-color: #F9FAFB;
    border-color: #9CA3AF;
}

QPushButton:pressed {
    background-color: #F3F4F6;
}

QPushButton:disabled {
    background-color: #F3F4F6;
    border-color: #E5E7EB;
    color: #9CA3AF;
}

QPushButton#primaryButton {
    background-color: #07C160;
    border: 1px solid #07C160;
    color: #FFFFFF;
    font-weight: 600;
    padding: 8px 18px;
}

QPushButton#primaryButton:hover {
    background-color: #06AD56;
    border-color: #06AD56;
}

QPushButton#primaryButton:pressed {
    background-color: #05964A;
    border-color: #05964A;
}

QPushButton#primaryButton:disabled {
    background-color: #A7E3C3;
    border-color: #A7E3C3;
    color: #FFFFFF;
}

QPushButton#secondaryButton {
    background-color: #FFFFFF;
    border: 1px solid #D1D5DB;
    color: #1F2937;
    font-weight: 500;
}

QPushButton#dangerButton {
    background-color: #FFFFFF;
    border: 1px solid #FCA5A5;
    color: #DC2626;
    font-weight: 500;
}

QPushButton#dangerButton:hover:enabled {
    background-color: #FEF2F2;
    border-color: #EF4444;
}

QPushButton#dangerButton:disabled {
    background-color: #F9FAFB;
    border-color: #E5E7EB;
    color: #9CA3AF;
}

QPushButton#ghostButton {
    background-color: transparent;
    border: 1px solid transparent;
    color: #4B5563;
    padding: 4px 10px;
}

QPushButton#ghostButton:hover {
    background-color: #F3F4F6;
    color: #111827;
}

QProgressBar {
    background-color: #E5E7EB;
    border: none;
    border-radius: 3px;
    min-height: 6px;
    max-height: 6px;
    text-align: center;
}

QProgressBar::chunk {
    background-color: #07C160;
    border-radius: 3px;
}

QPlainTextEdit {
    background-color: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
    padding: 8px;
    font-size: 12px;
    color: #374151;
}

QPlainTextEdit#briefEdit {
    background-color: #F9FAFB;
    border: 1px solid #D1D5DB;
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 12px;
    color: #111827;
}

QPlainTextEdit#briefEdit:focus {
    background-color: #FFFFFF;
    border: 1.5px solid #07C160;
}

QPlainTextEdit#markdownView {
    background-color: #FAFAFB;
    border: none;
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
    padding: 20px 24px;
    font-size: 13px;
    color: #1F2937;
}

QTextBrowser {
    background-color: #FFFFFF;
    border: none;
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
    padding: 12px;
}

QTextBrowser#articleBrowser, QTextBrowser#qaBrowser {
    background-color: #F3F4F6;
    border: none;
    border-bottom-left-radius: 12px;
    border-bottom-right-radius: 12px;
    padding: 0;
}

QScrollArea {
    background-color: transparent;
    border: none;
}

QSplitter::handle {
    background-color: transparent;
    width: 10px;
}

QListWidget#navList {
    background-color: transparent;
    border: none;
    outline: none;
}

QListWidget#navList::item {
    border-radius: 8px;
    padding: 10px 12px;
    margin: 2px 0;
    color: #374151;
    font-weight: 500;
}

QListWidget#navList::item:hover {
    background-color: #F3F4F6;
}

QListWidget#navList::item:selected {
    background-color: #ECFDF5;
    color: #047857;
    font-weight: 600;
}

QFrame#testResultBox[state="idle"] {
    background-color: #F9FAFB;
    border: 1px solid #E5E7EB;
    border-radius: 8px;
}

QFrame#testResultBox[state="running"] {
    background-color: #EFF6FF;
    border: 1px solid #BFDBFE;
    border-radius: 8px;
}

QFrame#testResultBox[state="ok"] {
    background-color: #ECFDF5;
    border: 1px solid #A7F3D0;
    border-radius: 8px;
}

QFrame#testResultBox[state="err"] {
    background-color: #FEF2F2;
    border: 1px solid #FECACA;
    border-radius: 8px;
}
"""


def apply_theme(app: QApplication) -> None:
    """为桌面应用配置统一浅色工作台样式与中文字体。"""
    app.setStyle("Fusion")
    font = QFont()
    if sys.platform == "darwin":
        font.setFamilies(["PingFang SC", "Helvetica Neue"])
    elif sys.platform == "win32":
        font.setFamilies(["Microsoft YaHei", "Segoe UI"])
    else:
        font.setFamilies(["Noto Sans CJK SC", "Sans"])
    font.setPointSize(13)
    app.setFont(font)
    app.setStyleSheet(APP_QSS)


def _gallery_page(inner_html: str) -> str:
    """用居中的编辑白纸卡片包裹右侧预览内容（适配 Qt QTextBrowser）。"""
    return f"""
    <html>
    <body style="background-color:#F3F4F6;color:#111827;margin:0;padding:0;">
      <table width="100%" cellspacing="0" cellpadding="24" bgcolor="#F3F4F6">
        <tr>
          <td align="center" valign="top">
            <table width="620" cellspacing="0" cellpadding="0" bgcolor="#FFFFFF"
                   style="border:1px solid #E5E7EB;">
              <tr>
                <td style="padding:32px 39px;text-align:left;">
                  {inner_html}
                </td>
              </tr>
            </table>
          </td>
        </tr>
      </table>
    </body>
    </html>
    """


def empty_preview_html() -> str:
    """生成右侧预览区未运行时的引导空状态页。"""
    inner = """
      <div style="text-align:center;margin-bottom:24px;">
        <p style="font-size:11px;color:#07C160;font-weight:700;letter-spacing:1.2px;margin:0 0 8px 0;">
          DENSIFY STUDIO
        </p>
        <h2 style="font-size:21px;color:#111827;margin:0 0 8px 0;line-height:1.35;">
          把本地长视频浓缩为可直接发布的公众号图文
        </h2>
        <p style="font-size:13px;color:#6B7280;margin:0;line-height:1.6;">
          视频全程保留在本机；每条结论可回溯到时间点，自动配图与微信内联排版就绪导出。
        </p>
      </div>
      <table width="100%" cellspacing="8" cellpadding="14" style="margin-top:8px;">
        <tr>
          <td width="33%" bgcolor="#F9FAFB" style="border:1px solid #E5E7EB;vertical-align:top;">
            <p style="font-size:12px;font-weight:700;color:#07C160;margin:0 0 6px 0;">01 · 素材与参考风格</p>
            <p style="font-size:12px;color:#4B5563;line-height:1.6;margin:0;">
              拖入本地视频，并粘贴公众号或网页链接作为写作风格参考。
            </p>
          </td>
          <td width="33%" bgcolor="#F9FAFB" style="border:1px solid #E5E7EB;vertical-align:top;">
            <p style="font-size:12px;font-weight:700;color:#07C160;margin:0 0 6px 0;">02 · 多模态事实融合</p>
            <p style="font-size:12px;color:#4B5563;line-height:1.6;margin:0;">
              语音转写、OCR 与画面理解对齐时间轴，抽取有证据支撑的原子事实。
            </p>
          </td>
          <td width="33%" bgcolor="#F9FAFB" style="border:1px solid #E5E7EB;vertical-align:top;">
            <p style="font-size:12px;font-weight:700;color:#07C160;margin:0 0 6px 0;">03 · 一键排版发布</p>
            <p style="font-size:12px;color:#4B5563;line-height:1.6;margin:0;">
              同窗预览微信排版、Markdown 原文与 QA 质检报告，一键复制粘贴发布。
            </p>
          </td>
        </tr>
      </table>
    """
    return _gallery_page(inner)


def wrap_preview_html(
    body_html: str,
    *,
    title: str = "",
    base_dir: Path | None = None,
    meta_text: str = "",
    cover_relpath: str | None = None,
) -> str:
    """将微信内联 HTML 包裹进适合 ``QTextBrowser`` 阅读的居中编辑纸张容器。"""
    effective_cover = cover_relpath
    if effective_cover is None and base_dir is not None and (base_dir / "cover.jpg").is_file():
        effective_cover = "cover.jpg"

    cover_block = ""
    if effective_cover:
        cover_block = (
            '<div style="margin:0 0 22px 0;">'
            f'<img width="540" src="{html.escape(effective_cover)}" alt="公众号封面" />'
            '<p style="margin:6px 0 0 0;font-size:11px;color:#9CA3AF;text-align:right;">'
            "公众号封面 · 900×383</p></div>"
        )

    # QTextBrowser 不会自动按 max-width 缩放未设 width 属性的 1080px 图片，预览副本统一收敛宽度。
    scaled_body = re.sub(
        r"<img\b([^>]*?)>",
        lambda match: (
            match.group(0)
            if re.search(r"\bwidth\s*=", match.group(1), re.IGNORECASE)
            else f'<img width="540"{match.group(1)}>'
        ),
        body_html,
        flags=re.IGNORECASE,
    )
    title_block = (
        f'<h1 style="font-size:22px;font-weight:700;color:#111827;margin:0 0 10px 0;line-height:1.4;">'
        f"{html.escape(title)}</h1>"
        if title
        else ""
    )
    meta_block = ""
    if meta_text:
        meta_block = (
            '<p style="font-size:12px;color:#6B7280;margin:0 0 18px 0;padding:0 0 14px 0;'
            'border-bottom:1px solid #E5E7EB;">'
            f"{html.escape(meta_text)}</p>"
        )
    elif title:
        meta_block = '<div style="margin:0 0 16px 0;border-bottom:1px solid #F3F4F6;"></div>'

    footer_block = (
        '<div style="margin-top:26px;padding-top:14px;border-top:1px solid #E5E7EB;'
        'font-size:12px;color:#9CA3AF;text-align:center;">'
        "排版已就绪 · 点击右上角「复制微信 HTML」可直接粘贴至公众号编辑器</div>"
        if title
        else ""
    )
    return _gallery_page(f"{cover_block}{title_block}{meta_block}{scaled_body}{footer_block}")


def render_qa_report_html(
    review: dict[str, Any] | None,
    *,
    manifest: dict[str, Any] | None = None,
) -> str:
    """渲染结构化 QA 质检与素材统计 HTML 面板。"""
    if not review:
        empty = """
          <div style="text-align:center;padding:24px 12px;">
            <p style="font-size:11px;color:#6B7280;font-weight:700;letter-spacing:1px;margin:0 0 8px 0;">
              QUALITY ASSURANCE
            </p>
            <h2 style="font-size:18px;color:#111827;margin:0 0 8px 0;">暂无 QA 质检报告</h2>
            <p style="font-size:13px;color:#6B7280;margin:0;line-height:1.6;">
              转换完成后将展示高重要度事实覆盖率、数字一致性、配图质量与异常明细。
            </p>
          </div>
        """
        return _gallery_page(empty)

    status_val = str(review.get("status") or "needs_review")
    banner_styles = {
        "approved": (
            "#ECFDF5",
            "#A7F3D0",
            "#047857",
            "QA 质检通过",
            "自动检查未发现异常，发布前请核对事实、图注与画面。",
        ),
        "needs_review": (
            "#FFFBEB",
            "#FDE68A",
            "#B45309",
            "建议人工复核",
            "存在可发布但建议核对的提示项，请逐条检查下方明细。",
        ),
        "failed": (
            "#FEF2F2",
            "#FECACA",
            "#B91C1C",
            "QA 质检未通过",
            "存在覆盖率过低或数字不一致等阻断问题，建议核对或重跑。",
        ),
    }
    bg, border, fg, heading, subtitle = banner_styles.get(
        status_val,
        ("#FFFBEB", "#FDE68A", "#B45309", "建议人工复核", "请结合下方质检明细核对文章内容。"),
    )

    coverage = dict(review.get("coverage") or {})
    rate = float(coverage.get("rate") or 0.0)
    covered = int(coverage.get("covered") or 0)
    high_total = int(coverage.get("high_importance_facts") or 0)

    events = dict(review.get("event_coverage") or {})
    density = dict(review.get("density") or {})
    chars = int(density.get("chars") or 0)
    facts_per_1k = float(density.get("facts_per_1000_chars") or 0.0)
    chars_per_image = float(density.get("chars_per_image") or 0.0)

    review_images = list(review.get("images") or (manifest or {}).get("images") or [])
    issues = list(review.get("issues") or [])
    warnings = list(review.get("warnings") or [])
    alert_count = len(issues) + len(warnings)

    frames = int(review.get("frames") or 0)
    transcript_segs = int(review.get("transcript_segments") or 0)
    vision_obs = int(review.get("vision_observations") or 0)
    ocr_blocks = int(review.get("ocr_blocks") or 0)

    banner_html = (
        f'<table width="100%" cellspacing="0" cellpadding="14" bgcolor="{bg}" '
        f'style="border:1px solid {border};margin-bottom:18px;"><tr><td>'
        f'<p style="margin:0 0 4px 0;font-size:15px;font-weight:700;color:{fg};">{html.escape(heading)}</p>'
        f'<p style="margin:0;font-size:12px;color:#374151;line-height:1.5;">{html.escape(subtitle)}</p>'
        "</td></tr></table>"
    )

    def _kpi_cell(label: str, value: str, sub: str) -> str:
        return (
            '<td width="25%" bgcolor="#F9FAFB" style="border:1px solid #E5E7EB;vertical-align:top;">'
            f'<p style="margin:0 0 4px 0;font-size:11px;color:#6B7280;">{html.escape(label)}</p>'
            f'<p style="margin:0 0 2px 0;font-size:18px;font-weight:700;color:#111827;">{html.escape(value)}</p>'
            f'<p style="margin:0;font-size:11px;color:#6B7280;">{html.escape(sub)}</p></td>'
        )

    coverage_cell = _kpi_cell("事实覆盖率", f"{rate:.0%}", f"{covered}/{high_total} 条核心事实")
    if events.get("total"):
        coverage_cell = _kpi_cell("入选事件覆盖率", f"{events['rate']:.0%}",
                                  f"{events['covered']}/{events['total']} 件 · 原始核心事实 {rate:.0%}")
    kpi_html = (
        '<table width="100%" cellspacing="6" cellpadding="10" style="margin-bottom:16px;"><tr>'
        + coverage_cell
        + _kpi_cell("成稿字数", f"{chars:,}", f"每千字 {facts_per_1k:.1f} 条事实")
        + _kpi_cell("文章配图", f"{len(review_images)} 张", f"约 {int(chars_per_image)} 字/图")
        + _kpi_cell("待核对项", f"{alert_count} 项", f"{len(issues)} 问题 · {len(warnings)} 提示")
        + "</tr></table>"
    )

    source_strip = (
        '<p style="margin:0 0 18px 0;padding:8px 12px;background-color:#F9FAFB;'
        'border:1px solid #E5E7EB;font-size:12px;color:#4B5563;">'
        f"多模态输入统计：抽帧 {frames} · 语音段 {transcript_segs}"
        f" · VLM 画面观察 {vision_obs} · OCR 文本块 {ocr_blocks}"
        "</p>"
    )

    detail_blocks: list[str] = [
        '<h3 style="font-size:14px;font-weight:600;color:#111827;margin:0 0 10px 0;">检查明细</h3>'
    ]
    if not issues and not warnings:
        detail_blocks.append(
            '<p style="margin:0 0 18px 0;padding:10px 12px;background-color:#ECFDF5;'
            'border:1px solid #A7F3D0;font-size:12px;color:#047857;">'
            "自动检查未发现异常，请核对实际内容。</p>"
        )
    else:
        for issue in issues:
            sev = str(issue.get("severity") or "warning").lower()
            is_err = sev == "error"
            badge_bg = "#FEF2F2" if is_err else "#FFFBEB"
            badge_fg = "#B91C1C" if is_err else "#B45309"
            code = html.escape(str(issue.get("code") or "ISSUE"))
            msg = html.escape(str(issue.get("message") or ""))
            detail_blocks.append(
                f'<p style="margin:0 0 8px 0;padding:8px 12px;background-color:{badge_bg};'
                'border:1px solid #E5E7EB;font-size:12px;line-height:1.5;color:#1F2937;">'
                f'<strong style="color:{badge_fg};">[{sev.upper()} · {code}]</strong> {msg}</p>'
            )
        for warn in warnings:
            detail_blocks.append(
                '<p style="margin:0 0 8px 0;padding:8px 12px;background-color:#F9FAFB;'
                'border:1px solid #E5E7EB;font-size:12px;line-height:1.5;color:#4B5563;">'
                f"<strong>[运行提示]</strong> {html.escape(str(warn))}</p>"
            )

    if events.get("total"):
        detail_blocks.append('<h3>入选事件</h3>')
        for item in events.get("items", []):
            result = "已覆盖" if item["covered"] else "缺少 " + "、".join(item["missing_ids"])
            detail_blocks.append(f'<p>{html.escape(result)}　{html.escape(item["summary"])}</p>')
        detail_blocks.append(f"<h3>原始核心事实覆盖率 {rate:.0%}（{covered}/{high_total}）</h3>")
    raw = review.get("raw_coverage") or {}
    if raw.get("total"):
        detail_blocks.append(f"<p>全部有效事实覆盖率 {raw['rate']:.0%}（{raw['covered']}/{raw['total']}）</p>")
    if review.get("omitted"):
        detail_blocks.append("<h3>提纲未采用的事实</h3>")
        for item in review["omitted"]:
            detail_blocks.append(f'<p>{html.escape(item["fact_id"])}　{html.escape(item["claim"])}<br>'
                                 f'<span style="color:#637069">{html.escape(item["reason"])}</span></p>')

    if review_images:
        detail_blocks.append(
            '<h3 style="font-size:14px;font-weight:600;color:#111827;margin:16px 0 8px 0;">配图评分明细</h3>'
        )
        rows_html = ""
        for img in review_images:
            path_str = html.escape(str(img.get("path") or ""))
            frame_idx = html.escape(str(img.get("frame_index") if img.get("frame_index") is not None else "-"))
            score_val = img.get("score")
            score_str = f"{float(score_val):.2f}" if score_val is not None else "-"
            low_conf = bool(img.get("low_confidence", False))
            state_str = "低置信" if low_conf else "正常"
            if img.get("needs_review"):
                state_str = "需核对"
            if score_val is None:
                state_str = "评分缺失"
            state_color = "#047857" if state_str == "正常" else "#B45309"
            detail = "<br>".join(html.escape(str(v)) for v in (img.get("caption"), img.get("reason")) if v)
            rows_html += (
                "<tr>"
                f'<td style="border-bottom:1px solid #F3F4F6;font-size:12px;color:#1F2937;">{path_str}</td>'
                f'<td style="border-bottom:1px solid #F3F4F6;font-size:12px;color:#4B5563;">{detail}</td>'
                f'<td style="border-bottom:1px solid #F3F4F6;font-size:12px;color:#4B5563;">#{frame_idx}</td>'
                f'<td style="border-bottom:1px solid #F3F4F6;font-size:12px;color:#1F2937;">{score_str}</td>'
                f'<td style="border-bottom:1px solid #F3F4F6;font-size:12px;'
                f'color:{state_color};font-weight:600;">{state_str}</td>'
                "</tr>"
            )
        detail_blocks.append(
            '<table width="100%" cellspacing="0" cellpadding="8" style="border:1px solid #E5E7EB;">'
            '<tr bgcolor="#F9FAFB">'
            '<th align="left" style="font-size:11px;color:#6B7280;border-bottom:1px solid #E5E7EB;">配图</th>'
            '<th align="left" style="font-size:11px;color:#6B7280;border-bottom:1px solid #E5E7EB;">图注与入选理由</th>'
            '<th align="left" style="font-size:11px;color:#6B7280;border-bottom:1px solid #E5E7EB;">源帧</th>'
            '<th align="left" style="font-size:11px;color:#6B7280;border-bottom:1px solid #E5E7EB;">评分</th>'
            '<th align="left" style="font-size:11px;color:#6B7280;border-bottom:1px solid #E5E7EB;">状态</th>'
            "</tr>"
            f"{rows_html}</table>"
        )

    return _gallery_page(f"{banner_html}{kpi_html}{source_strip}{''.join(detail_blocks)}")
