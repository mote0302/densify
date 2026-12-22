"""Densify 桌面主窗口（双栏工作台 + 参考链接抓取 + 微信排版预览）。"""

from __future__ import annotations

import asyncio
import html
import json
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QMimeData, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QCloseEvent, QDesktopServices, QDragEnterEvent, QDropEvent, QFontDatabase, QIcon
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from densify.core.config import Config
from densify.core.errors import DensifyError
from densify.desktop import config_io
from densify.desktop.clarify_dialog import ClarifyDialog
from densify.desktop.settings_dialog import SettingsDialog
from densify.desktop.sources_dialog import SourcesDialog
from densify.desktop.theme import empty_preview_html, render_qa_report_html, wrap_preview_html
from densify.desktop.worker import PipelineWorker, new_workspace
from densify.media.sources import VIDEO_EXTS, Source
from densify.pipeline.clarify import infer_source_hint
from densify.pipeline.runner import RunManager, RunState, next_resume_stage
from densify.writer.style import STYLE_PRESET_CHOICES
from densify.writer.style_fetch import fetch_style_url, is_url

SAMPLING_LABELS: list[tuple[str, str]] = [
    ("快速 · 帧少成本低", "fast"),
    ("标准 · 推荐平衡", "standard"),
    ("精细 · 帧多更完整", "thorough"),
]

_DOC_EXTS = frozenset({".md", ".txt"})
_BRIEF_TEMPLATE = (
    "【视频背景】拍摄时间/地点/人物或事件背景：\n"
    "【核心要点】希望重点展开的 2-3 个观点或细节：\n"
    "【期望章节】希望按哪些板块组织文章："
)


class _StyleFetchWorker(QThread):
    """后台抓取参考文章链接，避免阻塞桌面 UI。"""

    done = Signal(bool, str, str)

    def __init__(self, url: str) -> None:
        super().__init__()
        self.url = url

    def run(self) -> None:
        try:
            result = asyncio.run(fetch_style_url(self.url))
            title = str(result.get("title") or "无标题网页")
            chars = int(result.get("chars") or 0)
            self.done.emit(True, title, f"✓ 已提取 {chars:,} 字 · 《{title[:28]}》")
        except Exception as exc:
            self.done.emit(False, "", str(exc))


class MainWindow(QMainWindow):
    """双栏编辑工作台：左侧配置与运行控制，右侧实时排版预览与导出。"""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Densify · 视频转公众号图文")
        self.resize(1160, 780)
        self.setMinimumSize(960, 640)
        self.setAcceptDrops(True)

        self.worker: PipelineWorker | None = None
        self._style_worker: _StyleFetchWorker | None = None
        self.output_dir: Path | None = None
        self._sources: list[Source] = []
        self._source_icons: dict[str,QIcon] = {}
        self._history_runs: dict[str, RunState] = {}
        self._resumable_run: RunState | None = None
        self._active_run_id: str | None = None
        self._is_running = False

        root = QWidget(self)
        root_layout = QVBoxLayout(root)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        root_layout.addWidget(self._build_top_bar())

        workspace_wrap = QWidget()
        workspace_layout = QHBoxLayout(workspace_wrap)
        workspace_layout.setContentsMargins(16, 16, 16, 16)
        workspace_layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_left_pane())
        splitter.addWidget(self._build_right_pane())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([410, 710])

        workspace_layout.addWidget(splitter)
        root_layout.addWidget(workspace_wrap, 1)

        self.setCentralWidget(root)
        self._refresh_history()
        self._log(f"Densify 就绪 · 配置：{config_io.CONFIG_PATH}")

    def _build_top_bar(self) -> QFrame:
        bar = QFrame()
        bar.setObjectName("topBar")
        bar.setFixedHeight(56)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(20, 0, 20, 0)
        layout.setSpacing(12)

        brand = QLabel("Densify")
        brand.setObjectName("brandTitle")
        sub = QLabel("视频转公众号图文")
        sub.setObjectName("brandSub")
        layout.addWidget(brand)
        layout.addWidget(sub)
        layout.addStretch(1)

        hist_label = QLabel("历史记录")
        hist_label.setObjectName("hintLabel")
        self.history_combo = QComboBox()
        self.history_combo.setMinimumWidth(240)
        self.history_combo.currentIndexChanged.connect(self._on_history_selected)

        self.settings_button = QPushButton("设置")
        self.settings_button.setObjectName("secondaryButton")
        self.settings_button.clicked.connect(self._open_settings)

        layout.addWidget(hist_label)
        layout.addWidget(self.history_combo)
        layout.addWidget(self.settings_button)
        return bar

    def _build_left_pane(self) -> QScrollArea:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setMinimumWidth(370)
        scroll.setMaximumWidth(500)

        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 6, 0)
        layout.setSpacing(14)

        layout.addWidget(self._build_source_card())
        layout.addWidget(self._build_brief_card())
        layout.addWidget(self._build_options_card())
        layout.addWidget(self._build_run_card())
        layout.addStretch(1)

        scroll.setWidget(container)
        return scroll

    def _build_source_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("素材来源")
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        # 视频输入
        v_label = QLabel("原片目录或单个视频（可拖入）")
        v_label.setObjectName("fieldLabel")
        layout.addWidget(v_label)
        self.video_edit = QLineEdit()
        self.video_edit.setPlaceholderText("选择原片目录，或拖入单个视频")
        self.video_edit.textChanged.connect(self._clear_sources)
        layout.addWidget(self.video_edit)
        buttons = QHBoxLayout()
        folder = QPushButton("原片目录")
        folder.clicked.connect(self._pick_folder)
        video_btn = QPushButton("单个视频")
        video_btn.clicked.connect(self._pick_video)
        self.order_button = QPushButton("调整顺序")
        self.order_button.setEnabled(False)
        self.order_button.clicked.connect(self._edit_folder)
        for button in (folder,video_btn,self.order_button):
            button.setObjectName("secondaryButton")
            buttons.addWidget(button)
        layout.addLayout(buttons)
        self.source_summary = QLabel()
        self.source_summary.setWordWrap(True)
        self.source_summary.hide()
        layout.addWidget(self.source_summary)

        # 参考文章输入（URL 或本地文件）
        s_label = QLabel("参考文章（可选 · 模仿排版结构与语气）")
        s_label.setObjectName("fieldLabel")
        layout.addWidget(s_label)

        self.style_edit = QLineEdit()
        self.style_edit.setPlaceholderText("粘贴公众号/网页链接，或选择本地 .md/.txt")
        self.style_edit.textChanged.connect(self._on_style_text_changed)
        layout.addWidget(self.style_edit)

        style_actions = QHBoxLayout()
        style_actions.setSpacing(8)
        self.style_fetch_button = QPushButton("抓取预览")
        self.style_fetch_button.setObjectName("secondaryButton")
        self.style_fetch_button.clicked.connect(self._fetch_style_preview)
        style_browse_btn = QPushButton("本地文件")
        style_browse_btn.setObjectName("secondaryButton")
        style_browse_btn.clicked.connect(self._pick_style)
        style_clear_btn = QPushButton("清空")
        style_clear_btn.setObjectName("ghostButton")
        style_clear_btn.clicked.connect(self._clear_style)
        style_actions.addWidget(self.style_fetch_button)
        style_actions.addWidget(style_browse_btn)
        style_actions.addStretch(1)
        style_actions.addWidget(style_clear_btn)
        layout.addLayout(style_actions)

        self.style_status_label = QLabel("")
        self.style_status_label.setWordWrap(True)
        self.style_status_label.setObjectName("hintLabel")
        self.style_status_label.setVisible(False)
        layout.addWidget(self.style_status_label)

        # 输出目录
        o_label = QLabel("输出目录")
        o_label.setObjectName("fieldLabel")
        layout.addWidget(o_label)

        self.output_edit = QLineEdit(str(Path.home() / "Documents" / "Densify"))
        out_btn = QPushButton("更改")
        out_btn.setObjectName("secondaryButton")
        out_btn.clicked.connect(self._pick_output)
        layout.addLayout(self._hbox(self.output_edit, out_btn))

        return card

    def _build_brief_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(8)

        header = QHBoxLayout()
        header.setSpacing(6)
        title = QLabel("内容补充说明（可选）")
        title.setObjectName("cardTitle")
        self.brief_template_button = QPushButton("填入模板")
        self.brief_template_button.setObjectName("ghostButton")
        self.brief_template_button.clicked.connect(self._fill_brief_template)
        self.brief_clear_button = QPushButton("清空")
        self.brief_clear_button.setObjectName("ghostButton")
        self.brief_clear_button.clicked.connect(self._clear_brief)
        header.addWidget(title)
        header.addStretch(1)
        header.addWidget(self.brief_template_button)
        header.addWidget(self.brief_clear_button)
        layout.addLayout(header)

        self.brief_edit = QPlainTextEdit()
        self.brief_edit.setObjectName("briefEdit")
        self.brief_edit.setFixedHeight(96)
        self.brief_edit.setPlaceholderText(
            "补充视频背景、人物/地点专有名词、希望突出的要点或期望章节结构，辅助模型结合画面与语音成稿…"
        )
        self.brief_edit.textChanged.connect(self._on_brief_changed)
        layout.addWidget(self.brief_edit)

        self.brief_status_label = QLabel("将辅助事实抽取、提纲编排与正文写作")
        self.brief_status_label.setObjectName("hintLabel")
        layout.addWidget(self.brief_status_label)
        return card

    def _build_options_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        title = QLabel("生成参数")
        title.setObjectName("cardTitle")
        layout.addWidget(title)

        row = QHBoxLayout()
        row.setSpacing(12)

        left_col = QVBoxLayout()
        left_col.setSpacing(6)
        samp_label = QLabel("采样档位")
        samp_label.setObjectName("fieldLabel")
        self.sampling_combo = QComboBox()
        for label, value in SAMPLING_LABELS:
            self.sampling_combo.addItem(label, value)
        self.sampling_combo.setCurrentIndex(1)
        left_col.addWidget(samp_label)
        left_col.addWidget(self.sampling_combo)

        right_col = QVBoxLayout()
        right_col.setSpacing(6)
        chars_label = QLabel("正文上限")
        chars_label.setObjectName("fieldLabel")
        self.chars_spin = QSpinBox()
        self.chars_spin.setRange(500, 10000)
        self.chars_spin.setSingleStep(100)
        self.chars_spin.setValue(2000)
        self.chars_spin.setSuffix(" 字")
        right_col.addWidget(chars_label)
        right_col.addWidget(self.chars_spin)

        row.addLayout(left_col, 3)
        row.addLayout(right_col, 2)
        layout.addLayout(row)

        preset_label = QLabel("默认文风（未填参考文章时使用）")
        preset_label.setObjectName("fieldLabel")
        self.style_preset_combo = QComboBox()
        for label, value in STYLE_PRESET_CHOICES:
            self.style_preset_combo.addItem(label, value)
        self.style_preset_combo.setCurrentIndex(0)
        layout.addWidget(preset_label)
        layout.addWidget(self.style_preset_combo)

        self.ask_checkbox = QCheckBox("写作前看图补充（最多 3 张，可跳过）")
        self.ask_checkbox.setChecked(True)
        self.ask_checkbox.setToolTip("由文本模型挑选问题，取消勾选后直接生成。")
        layout.addWidget(self.ask_checkbox)
        return card

    def _build_run_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.start_button = QPushButton("开始转换")
        self.start_button.setObjectName("primaryButton")
        self.start_button.setMinimumHeight(40)
        self.start_button.clicked.connect(self._start)

        self.resume_button = QPushButton("断点续跑")
        self.resume_button.setObjectName("secondaryButton")
        self.resume_button.setMinimumHeight(40)
        self.resume_button.setEnabled(False)
        self.resume_button.clicked.connect(self._resume)

        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("dangerButton")
        self.cancel_button.setMinimumHeight(40)
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self._cancel)

        btn_row.addWidget(self.start_button, 1)
        btn_row.addWidget(self.resume_button)
        btn_row.addWidget(self.cancel_button)
        layout.addLayout(btn_row)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        layout.addWidget(self.progress)

        status_row = QHBoxLayout()
        self.status = QLabel("等待开始")
        self.status.setObjectName("statusLabel")
        self.log_toggle_button = QPushButton("收起日志 ▴")
        self.log_toggle_button.setObjectName("ghostButton")
        self.log_toggle_button.clicked.connect(self._toggle_log)
        status_row.addWidget(self.status, 1)
        status_row.addWidget(self.log_toggle_button)
        layout.addLayout(status_row)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(300)
        self.log.setFixedHeight(96)
        layout.addWidget(self.log)
        return card

    def _build_right_pane(self) -> QFrame:
        card = QFrame()
        card.setObjectName("previewCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶部工具栏：所有控件统一 32px 高度、垂直居中对齐
        toolbar = QFrame()
        toolbar.setObjectName("previewToolbar")
        toolbar.setFixedHeight(56)
        tb_layout = QHBoxLayout(toolbar)
        tb_layout.setContentsMargins(16, 0, 16, 0)
        tb_layout.setSpacing(8)

        self._segmented_bar = QFrame()
        self._segmented_bar.setObjectName("segmentedBar")
        self._segmented_bar.setFixedHeight(32)
        seg_layout = QHBoxLayout(self._segmented_bar)
        seg_layout.setContentsMargins(3, 3, 3, 3)
        seg_layout.setSpacing(2)

        self.tab_preview_btn = QPushButton("公众号预览")
        self.tab_markdown_btn = QPushButton("Markdown")
        self.tab_qa_btn = QPushButton("QA 质检")
        self._preview_tab_group = QButtonGroup(self)
        self._preview_tab_group.setExclusive(True)
        for idx, btn in enumerate((self.tab_preview_btn, self.tab_markdown_btn, self.tab_qa_btn)):
            btn.setObjectName("segmentBtn")
            btn.setCheckable(True)
            btn.setFixedHeight(26)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._preview_tab_group.addButton(btn, idx)
            seg_layout.addWidget(btn)
        self.tab_preview_btn.setChecked(True)

        self.qa_pill = QPushButton("未生成")
        self.qa_pill.setObjectName("pillMuted")
        self.qa_pill.setFixedHeight(32)
        self.qa_pill.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self.qa_pill.setCursor(Qt.CursorShape.PointingHandCursor)
        self.qa_pill.setToolTip("点击查看详细 QA 质检报告")
        self.qa_pill.clicked.connect(lambda: self._switch_preview_tab(2))

        self.copy_md_button = QPushButton("复制 MD")
        self.copy_md_button.setObjectName("toolbarSecondaryBtn")
        self.copy_md_button.setFixedHeight(32)
        self.copy_md_button.setEnabled(False)
        self.copy_md_button.clicked.connect(self._copy_markdown)

        self.open_button = QPushButton("打开目录")
        self.open_button.setObjectName("toolbarSecondaryBtn")
        self.open_button.setFixedHeight(32)
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self._open_output)

        self.copy_html_button = QPushButton("复制微信 HTML")
        self.copy_html_button.setObjectName("toolbarPrimaryBtn")
        self.copy_html_button.setFixedHeight(32)
        self.copy_html_button.setEnabled(False)
        self.copy_html_button.clicked.connect(self._copy_wechat_html)

        tb_layout.addWidget(self._segmented_bar, 0, Qt.AlignmentFlag.AlignVCenter)
        tb_layout.addWidget(self.qa_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        tb_layout.addStretch(1)
        tb_layout.addWidget(self.copy_md_button, 0, Qt.AlignmentFlag.AlignVCenter)
        tb_layout.addWidget(self.open_button, 0, Qt.AlignmentFlag.AlignVCenter)
        tb_layout.addWidget(self.copy_html_button, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(toolbar)

        # 文章标题与统计信息条（生成后显示，超长标题自动省略不挤压按钮）
        self.article_meta_bar = QFrame()
        self.article_meta_bar.setObjectName("articleMetaBar")
        self.article_meta_bar.setFixedHeight(38)
        self.article_meta_bar.setVisible(False)
        meta_layout = QHBoxLayout(self.article_meta_bar)
        meta_layout.setContentsMargins(20, 0, 20, 0)
        meta_layout.setSpacing(12)

        self.preview_title_label = QLabel("文章预览")
        self.preview_title_label.setObjectName("cardTitle")
        self.preview_title_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.meta_stats_label = QLabel("")
        self.meta_stats_label.setObjectName("hintLabel")
        meta_layout.addWidget(self.preview_title_label, 1)
        meta_layout.addWidget(self.meta_stats_label)
        layout.addWidget(self.article_meta_bar)

        # 内容区：公众号排版 / Markdown 原文 / QA 质检报告
        self.preview_stack = QStackedWidget()

        self.preview = QTextBrowser()
        self.preview.setObjectName("articleBrowser")
        self.preview.setOpenExternalLinks(True)
        self.preview.setHtml(empty_preview_html())

        self.markdown_view = QPlainTextEdit()
        self.markdown_view.setObjectName("markdownView")
        self.markdown_view.setReadOnly(True)
        self.markdown_view.setPlaceholderText("转换完成后将在此显示 Markdown 原文…")
        mono_font = QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        mono_font.setPointSize(12)
        self.markdown_view.setFont(mono_font)

        self.qa_view = QTextBrowser()
        self.qa_view.setObjectName("qaBrowser")
        self.qa_view.setOpenExternalLinks(True)
        self.qa_view.setHtml(render_qa_report_html(None))

        self.preview_stack.addWidget(self.preview)
        self.preview_stack.addWidget(self.markdown_view)
        self.preview_stack.addWidget(self.qa_view)
        self._preview_tab_group.idClicked.connect(self._switch_preview_tab)

        layout.addWidget(self.preview_stack, 1)
        return card

    @staticmethod
    def _hbox(edit: QLineEdit, button: QPushButton) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(edit, 1)
        row.addWidget(button)
        return row

    def _toggle_log(self) -> None:
        visible = not self.log.isVisible()
        self.log.setVisible(visible)
        self.log_toggle_button.setText("收起日志 ▴" if visible else "展开日志 ▾")

    def _on_style_text_changed(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            self.style_status_label.setVisible(False)
            return
        if is_url(clean):
            self.style_status_label.setStyleSheet("color: #4B5563;")
            self.style_status_label.setText("识别为网页链接；可点击「抓取预览」提前校验正文。")
            self.style_status_label.setVisible(True)
        else:
            path = Path(clean).expanduser()
            if path.is_file():
                chars = len(path.read_text(encoding="utf-8", errors="replace").strip())
                self.style_status_label.setStyleSheet("color: #047857;")
                self.style_status_label.setText(f"✓ 本地参考文章：{path.name}（{chars:,} 字）")
                self.style_status_label.setVisible(True)
            else:
                self.style_status_label.setVisible(False)

    def _fetch_style_preview(self) -> None:
        url = self.style_edit.text().strip()
        if not is_url(url):
            QMessageBox.information(self, "提示", "请先在参考文章框中输入以 http:// 或 https:// 开头的文章链接。")
            return
        if self._style_worker is not None and self._style_worker.isRunning():
            return
        self.style_fetch_button.setEnabled(False)
        self.style_status_label.setStyleSheet("color: #2563EB;")
        self.style_status_label.setText("正在抓取网页正文…")
        self.style_status_label.setVisible(True)

        worker = _StyleFetchWorker(url)
        worker.done.connect(self._on_style_fetched)
        self._style_worker = worker
        worker.start()

    def _on_style_fetched(self, ok: bool, title: str, message: str) -> None:
        del title
        self.style_fetch_button.setEnabled(True)
        if ok:
            self.style_status_label.setStyleSheet("color: #047857;")
            self.style_status_label.setText(message)
            self._log(f"参考链接抓取成功：{message}")
        else:
            self.style_status_label.setStyleSheet("color: #DC2626;")
            self.style_status_label.setText(f"抓取失败：{message}")
            self._log(f"参考链接抓取失败：{message}")

    def _clear_style(self) -> None:
        self.style_edit.clear()
        self.style_status_label.setVisible(False)

    def _on_brief_changed(self) -> None:
        count = len(self.brief_edit.toPlainText().strip())
        if count > 0:
            self.brief_status_label.setText(f"已填写 {count} 字 · 将辅助事实抽取、提纲与成稿")
        else:
            self.brief_status_label.setText("将辅助事实抽取、提纲编排与正文写作")

    def _fill_brief_template(self) -> None:
        existing = self.brief_edit.toPlainText().strip()
        if not existing:
            self.brief_edit.setPlainText(_BRIEF_TEMPLATE)
        else:
            self.brief_edit.setPlainText(f"{existing}\n\n{_BRIEF_TEMPLATE}")

    def _clear_brief(self) -> None:
        self.brief_edit.clear()

    def _switch_preview_tab(self, index: int) -> None:
        btn = self._preview_tab_group.button(index)
        if btn is not None:
            btn.setChecked(True)
        self.preview_stack.setCurrentIndex(index)

    def _set_qa_badge(self, status_value: str | None, *, issue_count: int = 0) -> None:
        suffix = f" ({issue_count})" if issue_count > 0 else ""
        if status_value == "approved":
            self.qa_pill.setText("● QA 通过")
            self.qa_pill.setObjectName("pillOk")
        elif status_value == "needs_review":
            self.qa_pill.setText(f"● 建议核对{suffix}")
            self.qa_pill.setObjectName("pillWarn")
        elif status_value == "failed":
            self.qa_pill.setText(f"● QA 未通过{suffix}")
            self.qa_pill.setObjectName("pillErr")
        else:
            self.qa_pill.setText("未生成")
            self.qa_pill.setObjectName("pillMuted")
        style = self.qa_pill.style()
        if style is not None:
            style.unpolish(self.qa_pill)
            style.polish(self.qa_pill)

    @staticmethod
    def _read_json_file(path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None
        return loaded if isinstance(loaded, dict) else None

    def _clear_article_views(self, *, preview_html: str) -> None:
        self.article_meta_bar.setVisible(False)
        self.preview_title_label.setText("文章预览")
        self.meta_stats_label.setText("")
        self.copy_md_button.setEnabled(False)
        self.markdown_view.clear()
        self.tab_qa_btn.setText("QA 质检")
        self.qa_view.setHtml(render_qa_report_html(None))
        self._set_qa_badge(None)
        self.preview.setHtml(preview_html)
        self._switch_preview_tab(0)

    def _render_article_preview(self, html_path: Path, title: str, review: dict[str, Any] | None = None) -> None:
        if html_path.is_file():
            out_dir = html_path.parent
            self.preview.setSearchPaths([str(out_dir)])
            raw_html = html_path.read_text(encoding="utf-8")

            loaded_review = review if review else self._read_json_file(out_dir / "review.json")
            loaded_manifest = self._read_json_file(out_dir / "manifest.json")

            md_path = out_dir / "article.md"
            md_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else ""
            self.markdown_view.setPlainText(md_text)
            self.copy_md_button.setEnabled(bool(md_text.strip()))

            density = dict((loaded_review or {}).get("density") or {})
            chars = int(density.get("chars") or len(md_text.strip()))
            read_min = max(1, round(chars / 400)) if chars else 1
            images = list((loaded_manifest or {}).get("images") or (loaded_review or {}).get("images") or [])
            has_cover = (out_dir / "cover.jpg").is_file()
            coverage = dict((loaded_review or {}).get("coverage") or {})

            meta_parts = [f"约 {chars:,} 字", f"预计阅读 {read_min} 分钟"]
            img_part = f"配图 {len(images)} 张" + (" · 含封面" if has_cover else "")
            meta_parts.append(img_part)
            events = (loaded_review or {}).get("event_coverage") or {}
            if events.get("total"):
                meta_parts.append(f"事件覆盖 {events['rate']:.0%}")
            elif "rate" in coverage:
                meta_parts.append(f"事实覆盖 {float(coverage['rate']):.0%}")
            meta_text = " · ".join(meta_parts)

            self.preview_title_label.setText(title or "文章预览")
            self.meta_stats_label.setText(meta_text)
            self.article_meta_bar.setVisible(True)
            self.preview.setHtml(
                wrap_preview_html(
                    raw_html,
                    title=title,
                    base_dir=out_dir,
                    meta_text=meta_text,
                )
            )

            issues = list((loaded_review or {}).get("issues") or [])
            warnings = list((loaded_review or {}).get("warnings") or [])
            alert_count = len(issues) + len(warnings)
            self.tab_qa_btn.setText(f"QA 质检 · {alert_count}" if alert_count > 0 else "QA 质检")
            self.qa_view.setHtml(render_qa_report_html(loaded_review, manifest=loaded_manifest))

            qa_status = str((loaded_review or {}).get("status") or "")
            self._set_qa_badge(qa_status or "needs_review", issue_count=alert_count)
            self._switch_preview_tab(0)
        else:
            self._clear_article_views(
                preview_html=wrap_preview_html(
                    f"<p>未找到 HTML 产物：{html.escape(str(html_path))}</p>",
                    title=title,
                )
            )

    def _refresh_history(self, select_run_id: str | None = None) -> None:
        self.history_combo.blockSignals(True)
        self.history_combo.clear()
        self.history_combo.addItem("当前新建工作区", "")
        self._history_runs.clear()
        try:
            runs = RunManager().list()
        except Exception:
            runs = []
        for item in runs[:30]:
            self._history_runs[item.id] = item
            title = str(item.article.get("title") or item.source_path.name)
            label = f"[{item.status}] {title[:22]} ({item.id[:6]})"
            self.history_combo.addItem(label, item.id)
        if select_run_id:
            idx = self.history_combo.findData(select_run_id)
            if idx >= 0:
                self.history_combo.setCurrentIndex(idx)
        self.history_combo.blockSignals(False)

    def _update_resume_button(self, run: RunState | None) -> None:
        stage = next_resume_stage(run) if run is not None else None
        if (
            run is not None
            and run.status in {"failed", "cancelled"}
            and stage is not None
            and not self._is_running
        ):
            self._resumable_run = run
            self.resume_button.setEnabled(True)
            self.resume_button.setText(f"从 {stage} 续跑")
        else:
            self._resumable_run = None
            self.resume_button.setEnabled(False)
            self.resume_button.setText("断点续跑")

    def _on_history_selected(self) -> None:
        run_id = str(self.history_combo.currentData() or "")
        if not run_id:
            if not self._is_running:
                self._update_resume_button(None)
            return
        if self._is_running or (self.worker is not None and self.worker.isRunning()):
            return
        run = self._history_runs.get(run_id)
        if run is None:
            return
        self._update_resume_button(run)
        self.video_edit.setText(str(run.source_path))
        self._clear_sources()
        if run.sources:
            self._set_sources(run.source_path, [
                Source(**{k: entry[k] for k in Source.__dataclass_fields__ if k in entry})
                for entry in run.sources
            ])
        out_dir = run.project_root / "output"
        html_path = out_dir / "article.html"
        self.output_dir = out_dir if out_dir.exists() else None
        self.open_button.setEnabled(self.output_dir is not None)
        self.copy_html_button.setEnabled(html_path.is_file())
        self.progress.setValue(int(run.progress * 100))
        self.status.setText(f"{run.stage} · {run.status}")
        self.brief_edit.setPlainText(run.brief)
        preset_idx = self.style_preset_combo.findData(run.style_preset)
        self.style_preset_combo.setCurrentIndex(preset_idx if preset_idx >= 0 else 0)
        if html_path.is_file():
            title = str(run.article.get("title") or run.source_path.name)
            self._render_article_preview(html_path, title, run.review)
        else:
            self._clear_article_views(
                preview_html=wrap_preview_html(
                    f"<p>运行状态：{html.escape(run.status)}</p><p>{html.escape(run.error or '')}</p>",
                    title=run.source_path.name,
                )
            )

    def _clear_sources(self) -> None:
        self._sources = []
        self._source_icons = {}
        self.order_button.setEnabled(False)
        self.source_summary.hide()

    def _set_sources(self, root: Path, items: list[Source]) -> None:
        self.video_edit.setText(str(root))
        self._sources = items
        selected = [x for x in items if x.included]
        self.order_button.setEnabled(True)
        duration = sum(x.duration_ms for x in selected) / 60000
        self.source_summary.setText(f"已选 {len(selected)} 条 · {duration:.1f} 分钟 · 按清单顺序生成一篇")
        self.source_summary.show()

    def _pick_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "选择原片目录", str(Path.home()))
        if folder:
            self._open_folder(Path(folder))

    def _edit_folder(self) -> None:
        self._open_folder(Path(self.video_edit.text()), self._sources)

    def _open_folder(self, root: Path, existing: list[Source] | None = None) -> bool:
        dialog = SourcesDialog(root.resolve(), existing or [], self, self._source_icons if existing else None)
        accepted = bool(dialog.exec())
        if accepted:
            self._set_sources(root.resolve(), dialog.items)
            self._source_icons = dialog.icons
        dialog.deleteLater()
        return accepted

    def _pick_video(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择视频", str(Path.home()),
            "视频文件 (*.mp4 *.mov *.mkv *.avi *.webm *.m4v *.mts *.m2ts);;所有文件 (*)"
        )
        if path:
            self.video_edit.setText(path)

    def _pick_style(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "选择参考文章", str(Path.home()), "Markdown (*.md *.txt);;所有文件 (*)"
        )
        if path:
            self.style_edit.setText(path)

    def _pick_output(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "选择输出目录", self.output_edit.text())
        if path:
            self.output_edit.setText(path)

    def _open_settings(self) -> None:
        dialog = SettingsDialog(self)
        dialog.exec()

    def _load_validated_config(self) -> Config | None:
        try:
            config = config_io.load()
        except DensifyError as exc:
            QMessageBox.critical(self, "配置错误", str(exc))
            return None
        if config.selected("llm") is None or config.selected("vlm") is None:
            QMessageBox.warning(
                self,
                "还没配置模型",
                "请先在「设置」里填写文本/视觉模型的 Base URL、模型名与 API Key。",
            )
            return None
        return config

    def _launch_worker(self, worker: PipelineWorker, *, output_dir: Path, preview_hint: str) -> None:
        self.output_dir = output_dir
        self._is_running = True
        self.ask_checkbox.setEnabled(False)
        self._resumable_run = None
        self.open_button.setEnabled(False)
        self.copy_html_button.setEnabled(False)
        self.start_button.setEnabled(False)
        self.resume_button.setEnabled(False)
        self.resume_button.setText("断点续跑")
        self.cancel_button.setEnabled(True)
        self._clear_article_views(
            preview_html=wrap_preview_html(f"<p style='color:#6B7280;'>{html.escape(preview_hint)}</p>")
        )
        worker.pictures_requested.connect(self._show_questions)
        worker.progress.connect(self._on_progress)
        worker.finished_ok.connect(self._on_finished)
        worker.failed.connect(self._on_failed)
        self.worker = worker
        worker.start()

    def _find_latest_run_for_output(self) -> RunState | None:
        if self._active_run_id and self._active_run_id in self._history_runs:
            return self._history_runs[self._active_run_id]
        if self.output_dir is not None:
            target_root = self.output_dir.parent
            for item in self._history_runs.values():
                if item.project_root == target_root:
                    return item
        return next(iter(self._history_runs.values()), None)

    def _start(self) -> None:
        source = Path(self.video_edit.text()).expanduser()
        if self.video_edit.text().strip() and source.is_dir():
            if not self._sources and not self._open_folder(source):
                return
            source = source.resolve()
        elif not source.is_file() or self._sources:
            QMessageBox.warning(self, "缺少素材", "请选择一个存在的原片目录或视频文件。")
            return

        style_text = self.style_edit.text().strip()
        style: Path | str | None = None
        if style_text:
            if is_url(style_text):
                style = style_text
            else:
                candidate = Path(style_text).expanduser()
                if not candidate.is_file():
                    QMessageBox.warning(self, "参考文章不存在", str(candidate))
                    return
                style = candidate

        config = self._load_validated_config()
        if config is None:
            return

        if config.selected("asr") is None:
            reply = QMessageBox.question(
                self,
                "未配置语音识别（ASR）",
                "尚未配置语音识别（ASR），将仅基于画面与文字生成，是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        output_root = Path(self.output_edit.text()).expanduser()
        workspace = new_workspace(output_root, source)
        self._active_run_id = None
        self._log(f"开始：{source} → {workspace}")
        worker = PipelineWorker(
            config,
            source=source,
            ask_before_writing=self.ask_checkbox.isChecked(),
            sources=self._sources,
            workspace=workspace,
            style=style,
            target_chars=self.chars_spin.value(),
            sampling=str(self.sampling_combo.currentData()),
            style_preset=str(self.style_preset_combo.currentData() or "auto"),
            brief=self.brief_edit.toPlainText().strip(),
        )
        self._launch_worker(
            worker,
            output_dir=workspace / "output",
            preview_hint="正在分析视频并抽取核心事实，完成后将在这里渲染排版预览…",
        )

    def _resume(self) -> None:
        run = self._resumable_run
        if run is None:
            return
        stage = next_resume_stage(run)
        if stage is None:
            self._update_resume_button(None)
            return
        if self._is_running or (self.worker is not None and self.worker.isRunning()):
            return
        config = self._load_validated_config()
        if config is None:
            return

        self._active_run_id = run.id
        self._log(f"续跑：{run.source_path.name}（从 {stage} 继续，跳过已完成阶段）")
        worker = PipelineWorker(
            config,
            source=run.source_path,
            workspace=run.project_root,
            style=run.style_url or run.style_path,
            target_chars=run.target_chars,
            sampling=run.sampling,
            style_preset=str(self.style_preset_combo.currentData() or run.style_preset or "auto"),
            brief=self.brief_edit.toPlainText().strip(),
            resume_run=run,
            ask_before_writing=self.ask_checkbox.isChecked(),
            from_stage=stage,
        )
        self._launch_worker(
            worker,
            output_dir=run.project_root / "output",
            preview_hint=f"正在从 {stage} 阶段断点续跑，已完成的抽取与识别结果将直接复用…",
        )

    def _show_questions(self, cards: list[dict[str, Any]], notice: str) -> None:
        worker = self.worker
        if not worker or self.sender() is not worker or not worker.isRunning():
            return
        try:
            dialog = ClarifyDialog(
                cards,
                notice,
                self,
                default_topic=infer_source_hint(worker.source),
            )
            dialog.exec()
            if dialog.cancelled:
                worker.request_cancel()
            worker.answer_pictures(dialog.response())
            dialog.deleteLater()
        except Exception as exc:
            self._log(f"看图补充窗口失败，已取消任务：{exc}")
            worker.request_cancel()

    def _cancel(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self.cancel_button.setEnabled(False)
            self.status.setText("正在取消…")
            self._log("用户请求取消转换")
            self.worker.request_cancel()

    def _on_progress(self, stage: str, progress: float, message: str) -> None:
        self.progress.setValue(int(progress * 100))
        self.status.setText(f"{stage} · {message}")
        if message:
            self._log(f"[{stage}] {message}")

    def _on_finished(self, title: str, output_dir: str, html_path: str) -> None:
        del output_dir
        self._is_running = False
        self.ask_checkbox.setEnabled(True)
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.open_button.setEnabled(True)
        self.progress.setValue(100)
        self.status.setText("转换完成")
        self._log(f"完成：{title}")
        self._refresh_history()
        matched = self._find_latest_run_for_output()
        if matched is not None:
            self._refresh_history(select_run_id=matched.id)
        self._update_resume_button(matched)
        path = Path(html_path)
        self.copy_html_button.setEnabled(path.is_file())
        self._render_article_preview(path, title)

    def _on_failed(self, message: str) -> None:
        self._is_running = False
        self.ask_checkbox.setEnabled(True)
        self.start_button.setEnabled(True)
        self.cancel_button.setEnabled(False)
        self.status.setText("转换失败")
        self._log(f"失败：{message}")
        self._refresh_history()
        matched = self._find_latest_run_for_output()
        if matched is not None:
            self._refresh_history(select_run_id=matched.id)
        self._update_resume_button(matched)
        self._clear_article_views(
            preview_html=wrap_preview_html(
                f"<p style='color:#B91C1C;'>{html.escape(message)}</p>",
                title="转换失败",
            )
        )
        QMessageBox.critical(self, "转换失败", message)

    def _copy_markdown(self) -> None:
        if self.output_dir is None:
            return
        md_path = self.output_dir / "article.md"
        if not md_path.is_file():
            return
        md_text = md_path.read_text(encoding="utf-8")
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(md_text)
            self.status.setText("已复制 Markdown 原文到剪贴板")
            self._log("已复制 article.md 到剪贴板")
            self.copy_md_button.setText("✓ 已复制")
            QTimer.singleShot(1800, lambda: self.copy_md_button.setText("复制 MD"))

    def _copy_wechat_html(self) -> None:
        if self.output_dir is None:
            return
        html_path = self.output_dir / "article.html"
        md_path = self.output_dir / "article.md"
        if not html_path.is_file():
            return
        html_text = html_path.read_text(encoding="utf-8")
        plain_text = md_path.read_text(encoding="utf-8") if md_path.is_file() else html_text
        mime = QMimeData()
        mime.setHtml(html_text)
        mime.setText(plain_text)
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setMimeData(mime)
            self.status.setText("已复制微信富文本 HTML 到剪贴板")
            self._log("已复制 article.html 到剪贴板（粘贴到公众号后需手动上传 images/ 内配图）")
            self.copy_html_button.setText("✓ 已复制")
            QTimer.singleShot(1800, lambda: self.copy_html_button.setText("复制微信 HTML"))

    def _open_output(self) -> None:
        if self.output_dir is not None and self.output_dir.exists():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.output_dir)))

    def _log(self, message: str) -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.appendPlainText(f"{stamp}  {message}")

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragEnterEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        urls = event.mimeData().urls()
        for url in urls:
            if not url.isLocalFile():
                continue
            path = Path(url.toLocalFile())
            suffix = path.suffix.lower()
            if path.is_dir():
                self._open_folder(path)
            elif suffix in VIDEO_EXTS:
                self.video_edit.setText(str(path))
                self._log(f"拖入视频：{path.name}")
            elif suffix in _DOC_EXTS:
                self.style_edit.setText(str(path))
                self._log(f"拖入参考文章：{path.name}")
        event.acceptProposedAction()

    def closeEvent(self, event: QCloseEvent) -> None:
        """关窗时安全停止后台线程，防止 QThread 未退出崩溃。"""
        if self._style_worker is not None and self._style_worker.isRunning():
            self._style_worker.wait(2000)
        if self.worker is not None and self.worker.isRunning():
            self.worker.request_cancel()
            if not self.worker.wait(5000):
                event.ignore()
                self.status.setText("正在等待当前原片处理停止，结束后自动关闭")
                self.worker.finished.connect(self.close)
                if not self.worker.isRunning():
                    QTimer.singleShot(0, self.close)
                return
        event.accept()
