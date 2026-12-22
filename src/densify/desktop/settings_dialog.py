"""Provider 设置对话框：macOS 偏好设置风格（左侧导航 + 卡片表单 + 内联测试结果）。"""

from __future__ import annotations

import asyncio
import os
import tempfile
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from densify.core.config import ProviderConfig, Task
from densify.desktop import config_io
from densify.providers.secrets import normalize_bearer_token
from densify.providers.testing import test_provider_config


class _TestWorker(QThread):
    """后台测试单个 provider 连通性。"""

    done = Signal(bool, str)

    def __init__(
        self,
        *,
        task: Task,
        raw_entry: dict[str, Any],
        secret_field: str | None = None,
        secret_value: str = "",
    ) -> None:
        super().__init__()
        self.task = task
        self.raw_entry = dict(raw_entry)
        self.secret_field = secret_field
        self.secret_value = secret_value

    def run(self) -> None:
        try:
            with tempfile.TemporaryDirectory() as tmpdir:
                entry = dict(self.raw_entry)
                if self.secret_field and self.secret_value.strip():
                    secret_path = Path(tmpdir) / "secret"
                    secret_path.write_text(self.secret_value.strip(), encoding="utf-8")
                    os.chmod(secret_path, 0o600)
                    entry[self.secret_field] = f"file:{secret_path}"
                cfg = ProviderConfig.model_validate(entry)
                result = asyncio.run(test_provider_config(self.task, "test", cfg))
                msg = f"连接成功（耗时 {result['latency_ms']} ms）· {result['detail']}"
                self.done.emit(True, msg)
        except Exception as exc:
            self.done.emit(False, str(exc))


class SettingsDialog(QDialog):
    """读写 ``~/.densify/config.toml`` 与 0600 密钥文件。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("偏好设置 · Densify")
        self.resize(800, 580)
        self.setMinimumSize(720, 520)
        self._test_worker: _TestWorker | None = None
        self._active_test_btn: QPushButton | None = None
        self._active_result_box: tuple[QFrame, QLabel] | None = None

        raw = config_io.read_raw()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # 左侧导航栏
        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setFixedWidth(205)
        side_layout = QVBoxLayout(sidebar)
        side_layout.setContentsMargins(14, 20, 14, 16)
        side_layout.setSpacing(10)

        nav_title = QLabel("偏好设置")
        nav_title.setObjectName("cardTitle")
        side_layout.addWidget(nav_title)

        self.nav_list = QListWidget()
        self.nav_list.setObjectName("navList")
        self.nav_list.addItems(["文本 / 视觉模型", "语音识别 (ASR)", "文字识别 (OCR)"])
        self.nav_list.setCurrentRow(0)
        side_layout.addWidget(self.nav_list, 1)

        sec_note = QLabel(f"配置文件：\n{config_io.CONFIG_PATH}\n密钥存 0600 独立文件")
        sec_note.setObjectName("hintLabel")
        sec_note.setWordWrap(True)
        side_layout.addWidget(sec_note)

        body.addWidget(sidebar)

        # 右侧内容区
        right_wrap = QWidget()
        right_wrap.setStyleSheet("background-color: #FFFFFF;")
        right_layout = QVBoxLayout(right_wrap)
        right_layout.setContentsMargins(0, 0, 0, 0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        self.pages = QStackedWidget()
        self.pages.addWidget(self._build_llm_tab(raw))
        self.pages.addWidget(self._build_asr_tab(raw))
        self.pages.addWidget(self._build_ocr_tab(raw))
        self.nav_list.currentRowChanged.connect(self.pages.setCurrentIndex)

        scroll.setWidget(self.pages)
        right_layout.addWidget(scroll, 1)
        body.addWidget(right_wrap, 1)
        root.addLayout(body, 1)

        # 底部操作栏
        footer = QFrame()
        footer.setObjectName("dialogFooter")
        footer.setFixedHeight(60)
        f_layout = QHBoxLayout(footer)
        f_layout.setContentsMargins(20, 0, 20, 0)
        f_layout.setSpacing(10)

        cancel_btn = QPushButton("取消")
        cancel_btn.setObjectName("secondaryButton")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("保存设置")
        save_btn.setObjectName("primaryButton")
        save_btn.clicked.connect(self._save)

        f_layout.addStretch(1)
        f_layout.addWidget(cancel_btn)
        f_layout.addWidget(save_btn)
        root.addWidget(footer)

    @staticmethod
    def _provider(raw: dict[str, Any], task: str) -> dict[str, Any]:
        providers = raw.get("providers", {})
        if not isinstance(providers, dict):
            return {}
        entries = providers.get(task, {})
        if not isinstance(entries, dict):
            return {}
        default = entries.get("default", {})
        return default if isinstance(default, dict) else {}

    @staticmethod
    def _timeout(raw: dict[str, Any], default: int) -> int:
        value = raw.get("timeout_s")
        if value is None:
            return default
        try:
            return int(str(value))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _field_block(label_text: str, widget: QWidget) -> QVBoxLayout:
        box = QVBoxLayout()
        box.setSpacing(5)
        lbl = QLabel(label_text)
        lbl.setObjectName("fieldLabel")
        box.addWidget(lbl)
        box.addWidget(widget)
        return box

    @staticmethod
    def _secret_widget(edit: QLineEdit) -> QWidget:
        edit.setEchoMode(QLineEdit.EchoMode.Password)
        container = QWidget()
        row = QHBoxLayout(container)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        toggle = QPushButton("显示")
        toggle.setObjectName("ghostButton")
        toggle.setCheckable(True)
        toggle.setFixedWidth(54)

        def _on_toggle(checked: bool) -> None:
            edit.setEchoMode(QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password)
            toggle.setText("隐藏" if checked else "显示")

        toggle.toggled.connect(_on_toggle)
        row.addWidget(edit, 1)
        row.addWidget(toggle)
        return container

    @staticmethod
    def _make_test_box(default_hint: str) -> tuple[QFrame, QLabel]:
        box = QFrame()
        box.setObjectName("testResultBox")
        box.setProperty("state", "idle")
        layout = QVBoxLayout(box)
        layout.setContentsMargins(12, 10, 12, 10)
        label = QLabel(default_hint)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setObjectName("hintLabel")
        layout.addWidget(label)
        return box, label

    @staticmethod
    def _set_test_state(pair: tuple[QFrame, QLabel], state: str, text: str) -> None:
        box, label = pair
        box.setProperty("state", state)
        colors = {
            "idle": "#6B7280",
            "running": "#1D4ED8",
            "ok": "#047857",
            "err": "#B91C1C",
        }
        label.setStyleSheet(f"color: {colors.get(state, '#374151')}; font-size: 12px;")
        label.setText(text)
        style = box.style()
        if style is not None:
            style.unpolish(box)
            style.polish(box)

    @staticmethod
    def _page_header(title_text: str, desc_text: str) -> QVBoxLayout:
        header = QVBoxLayout()
        header.setSpacing(4)
        title = QLabel(title_text)
        title.setObjectName("pageTitle")
        desc = QLabel(desc_text)
        desc.setObjectName("hintLabel")
        desc.setWordWrap(True)
        header.addWidget(title)
        header.addWidget(desc)
        return header

    def _build_llm_tab(self, raw: dict[str, Any]) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        layout.addLayout(
            self._page_header(
                "文本与视觉大模型",
                "用于视频画面帧理解（VLM）、原子事实抽取与成稿（OpenAI Chat Completions 兼容接口）。",
            )
        )

        llm = self._provider(raw, "llm")
        card = QFrame()
        card.setObjectName("subCard")
        c_layout = QVBoxLayout(card)
        c_layout.setContentsMargins(16, 14, 16, 14)
        c_layout.setSpacing(12)

        self.llm_base = QLineEdit(str(llm.get("base_url", "https://dashscope.aliyuncs.com/compatible-mode/v1")))
        self.llm_model = QLineEdit(str(llm.get("model", "qwen3.8-flash")))
        self.llm_key = QLineEdit(config_io.read_secret("llm"))
        self.llm_key.setPlaceholderText("输入 API Key")
        self.llm_timeout = QSpinBox()
        self.llm_timeout.setRange(10, 3600)
        self.llm_timeout.setValue(self._timeout(llm, 240))
        self.llm_timeout.setSuffix(" 秒")
        self.llm_disable_thinking = QCheckBox("关闭思考模式（enable_thinking=false，Qwen3 / 3.8 推荐）")
        self.llm_disable_thinking.setChecked(llm.get("enable_thinking") is not True)

        c_layout.addLayout(self._field_block("Base URL", self.llm_base))
        row2 = QHBoxLayout()
        row2.setSpacing(12)
        row2.addLayout(self._field_block("模型名称", self.llm_model), 2)
        row2.addLayout(self._field_block("单次请求超时", self.llm_timeout), 1)
        c_layout.addLayout(row2)
        c_layout.addLayout(self._field_block("API Key", self._secret_widget(self.llm_key)))
        c_layout.addWidget(self.llm_disable_thinking)
        layout.addWidget(card)

        test_btns = QHBoxLayout()
        test_btns.setSpacing(10)
        self.llm_test_btn = QPushButton("测试文本模型")
        self.llm_test_btn.setObjectName("secondaryButton")
        self.vlm_test_btn = QPushButton("测试视觉模型")
        self.vlm_test_btn.setObjectName("secondaryButton")
        self.llm_test_btn.clicked.connect(lambda: self._test_llm("llm", self.llm_test_btn))
        self.vlm_test_btn.clicked.connect(lambda: self._test_llm("vlm", self.vlm_test_btn))
        test_btns.addWidget(self.llm_test_btn)
        test_btns.addWidget(self.vlm_test_btn)
        test_btns.addStretch(1)
        layout.addLayout(test_btns)

        self.llm_test_pair = self._make_test_box("填写后可点击上方按钮就地测试文本/视觉接口连通性。")
        layout.addWidget(self.llm_test_pair[0])
        layout.addStretch(1)
        return page

    def _build_asr_tab(self, raw: dict[str, Any]) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        layout.addLayout(
            self._page_header(
                "语音识别（ASR）",
                "支持阿里千问 OpenAI 兼容（Chat 音频）、Whisper Audio Transcriptions 与阿里 NLS 实时流。",
            )
        )

        asr = self._provider(raw, "asr")
        top_card = QFrame()
        top_card.setObjectName("subCard")
        t_layout = QHBoxLayout(top_card)
        t_layout.setContentsMargins(16, 14, 16, 14)
        t_layout.setSpacing(12)

        self.asr_type = QComboBox()
        self.asr_type.addItem("千问 ASR（qwen-audio-3.1 / qwen3-asr-flash · 推荐）", "openai_chat_asr")
        self.asr_type.addItem("OpenAI 兼容 · Audio Transcriptions（Whisper / 小米）", "xiaomi_audio")
        self.asr_type.addItem("阿里 NLS 实时流（WebSocket）", "aliyun_nls")

        raw_asr_type = str(asr.get("type", "openai_chat_asr"))
        alias_map = {"qwen_asr": "openai_chat_asr", "openai_audio": "xiaomi_audio"}
        normalized_asr_type = alias_map.get(raw_asr_type, raw_asr_type)
        index = self.asr_type.findData(normalized_asr_type)
        self.asr_type.setCurrentIndex(index if index >= 0 else 0)

        self.asr_timeout = QSpinBox()
        self.asr_timeout.setRange(30, 3600)
        self.asr_timeout.setValue(self._timeout(asr, 900))
        self.asr_timeout.setSuffix(" 秒")

        t_layout.addLayout(self._field_block("服务协议", self.asr_type), 2)
        t_layout.addLayout(self._field_block("整段超时", self.asr_timeout), 1)
        layout.addWidget(top_card)

        self.asr_stack = QStackedWidget()

        openai_card = QFrame()
        openai_card.setObjectName("subCard")
        x_layout = QVBoxLayout(openai_card)
        x_layout.setContentsMargins(16, 14, 16, 14)
        x_layout.setSpacing(12)
        self.asr_base = QLineEdit(str(asr.get("base_url", "")))
        default_model = "qwen-audio-3.1-asr-flash" if normalized_asr_type == "openai_chat_asr" else "whisper-large-v3"
        self.asr_model = QLineEdit(str(asr.get("model") or default_model))
        self.asr_key = QLineEdit(config_io.read_secret("asr"))
        self.asr_key.setPlaceholderText("输入 ASR API Key（同平台可复用文本模型 Key）")
        x_layout.addLayout(self._field_block("Base URL", self.asr_base))
        x_layout.addLayout(self._field_block("模型名称", self.asr_model))
        x_layout.addLayout(self._field_block("API Key", self._secret_widget(self.asr_key)))

        reuse_row = QHBoxLayout()
        self.asr_reuse_key_btn = QPushButton("复用文本模型 Key")
        self.asr_reuse_key_btn.setObjectName("ghostButton")
        self.asr_reuse_key_btn.clicked.connect(self._reuse_llm_key_for_asr)
        reuse_note = QLabel(
            "支持千问原生（qwen-audio-3.1-asr-flash）与 OpenAI 兼容（qwen3-asr-flash），"
            "自动匹配协议并按 30 秒切片，无需上传公网。"
        )
        reuse_note.setObjectName("hintLabel")
        reuse_note.setWordWrap(True)
        reuse_row.addWidget(reuse_note, 1)
        reuse_row.addWidget(self.asr_reuse_key_btn)
        x_layout.addLayout(reuse_row)
        self.asr_stack.addWidget(openai_card)

        aliyun_card = QFrame()
        aliyun_card.setObjectName("subCard")
        a_layout = QVBoxLayout(aliyun_card)
        a_layout.setContentsMargins(16, 14, 16, 14)
        a_layout.setSpacing(12)
        self.nls_app_key = QLineEdit(str(asr.get("app_key", "")))
        self.nls_ak = QLineEdit(str(asr.get("access_key_id", "")))
        self.nls_sk = QLineEdit(config_io.read_secret("asr_secret"))
        self.nls_region = QLineEdit(str(asr.get("region", "cn-shanghai")))
        a_row = QHBoxLayout()
        a_row.setSpacing(12)
        a_row.addLayout(self._field_block("App Key", self.nls_app_key), 2)
        a_row.addLayout(self._field_block("Region", self.nls_region), 1)
        a_layout.addLayout(a_row)
        a_layout.addLayout(self._field_block("AccessKey ID", self.nls_ak))
        a_layout.addLayout(self._field_block("AccessKey Secret", self._secret_widget(self.nls_sk)))
        self.asr_stack.addWidget(aliyun_card)

        self.asr_type.currentIndexChanged.connect(self._on_asr_type_changed)
        self._on_asr_type_changed()
        layout.addWidget(self.asr_stack)

        asr_btn_row = QHBoxLayout()
        self.asr_test_btn = QPushButton("测试语音识别（1s 探针音频）")
        self.asr_test_btn.setObjectName("secondaryButton")
        self.asr_test_btn.clicked.connect(self._test_asr)
        asr_btn_row.addWidget(self.asr_test_btn)
        asr_btn_row.addStretch(1)
        layout.addLayout(asr_btn_row)

        self.asr_test_pair = self._make_test_box("点击测试将发送 1 秒合成音频探针，验证鉴权与服务响应。")
        layout.addWidget(self.asr_test_pair[0])
        layout.addStretch(1)
        return page

    def _build_ocr_tab(self, raw: dict[str, Any]) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        layout.addLayout(
            self._page_header(
                "文字识别（OCR）",
                "提取画面标题文字与底部硬字幕带；默认进程内运行 RapidOCR，无需额外配置。",
            )
        )

        ocr = self._provider(raw, "ocr")
        top_card = QFrame()
        top_card.setObjectName("subCard")
        t_layout = QHBoxLayout(top_card)
        t_layout.setContentsMargins(16, 14, 16, 14)
        t_layout.setSpacing(12)

        self.ocr_type = QComboBox()
        self.ocr_type.addItem("RapidOCR（进程内 · 无需配置）", "rapidocr")
        self.ocr_type.addItem("阿里 OCR（云端接口）", "aliyun_ocr")
        index = self.ocr_type.findData(str(ocr.get("type", "rapidocr")))
        if index >= 0:
            self.ocr_type.setCurrentIndex(index)

        self.ocr_timeout = QSpinBox()
        self.ocr_timeout.setRange(5, 300)
        self.ocr_timeout.setValue(self._timeout(ocr, 60))
        self.ocr_timeout.setSuffix(" 秒")

        t_layout.addLayout(self._field_block("识别引擎", self.ocr_type), 2)
        t_layout.addLayout(self._field_block("单张超时", self.ocr_timeout), 1)
        layout.addWidget(top_card)

        self.ocr_stack = QStackedWidget()

        local_card = QFrame()
        local_card.setObjectName("subCard")
        l_layout = QVBoxLayout(local_card)
        l_layout.setContentsMargins(16, 14, 16, 14)
        l_note = QLabel("RapidOCR（PP-OCR ONNX）随应用本地运行，离线可用，无网络请求与额外费用。")
        l_note.setObjectName("hintLabel")
        l_note.setWordWrap(True)
        l_layout.addWidget(l_note)
        self.ocr_stack.addWidget(local_card)

        aliyun_card = QFrame()
        aliyun_card.setObjectName("subCard")
        a_layout = QVBoxLayout(aliyun_card)
        a_layout.setContentsMargins(16, 14, 16, 14)
        a_layout.setSpacing(12)
        self.ocr_endpoint = QLineEdit(
            str(ocr.get("endpoint", "https://ocr-api.cn-hangzhou.aliyuncs.com"))
        )
        self.ocr_ak = QLineEdit(str(ocr.get("access_key_id", "")))
        self.ocr_sk = QLineEdit(config_io.read_secret("ocr_secret"))
        a_layout.addLayout(self._field_block("Endpoint", self.ocr_endpoint))
        a_layout.addLayout(self._field_block("AccessKey ID", self.ocr_ak))
        a_layout.addLayout(self._field_block("AccessKey Secret", self._secret_widget(self.ocr_sk)))
        self.ocr_stack.addWidget(aliyun_card)

        self.ocr_type.currentIndexChanged.connect(self.ocr_stack.setCurrentIndex)
        self.ocr_stack.setCurrentIndex(max(0, self.ocr_type.currentIndex()))
        layout.addWidget(self.ocr_stack)

        ocr_btn_row = QHBoxLayout()
        self.ocr_test_btn = QPushButton("测试文字识别")
        self.ocr_test_btn.setObjectName("secondaryButton")
        self.ocr_test_btn.clicked.connect(self._test_ocr)
        ocr_btn_row.addWidget(self.ocr_test_btn)
        ocr_btn_row.addStretch(1)
        layout.addLayout(ocr_btn_row)

        self.ocr_test_pair = self._make_test_box("点击测试将生成样本图校验 OCR 引擎初始化与识别输出。")
        layout.addWidget(self.ocr_test_pair[0])
        layout.addStretch(1)
        return page

    def _run_test(
        self,
        *,
        button: QPushButton,
        result_pair: tuple[QFrame, QLabel],
        task: Task,
        raw_entry: dict[str, Any],
        secret_field: str | None = None,
        secret_value: str = "",
    ) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            return
        self._active_test_btn = button
        self._active_result_box = result_pair
        button.setEnabled(False)
        self._set_test_state(result_pair, "running", "正在发起连接测试，请稍候…")
        worker = _TestWorker(
            task=task,
            raw_entry=raw_entry,
            secret_field=secret_field,
            secret_value=secret_value,
        )
        worker.done.connect(self._on_test_done)
        self._test_worker = worker
        worker.start()

    def _on_test_done(self, ok: bool, message: str) -> None:
        if self._active_test_btn is not None:
            self._active_test_btn.setEnabled(True)
            self._active_test_btn = None
        if self._active_result_box is not None:
            self._set_test_state(self._active_result_box, "ok" if ok else "err", message)

    def _test_llm(self, task: Task, button: QPushButton) -> None:
        entry = {
            "type": "openai_chat",
            "base_url": self.llm_base.text().strip(),
            "model": self.llm_model.text().strip(),
            "timeout_s": self.llm_timeout.value(),
            "enable_thinking": not self.llm_disable_thinking.isChecked(),
        }
        self._run_test(
            button=button,
            result_pair=self.llm_test_pair,
            task=task,
            raw_entry=entry,
            secret_field="api_key_ref",
            secret_value=self.llm_key.text(),
        )

    def _reuse_llm_key_for_asr(self) -> None:
        key = self.llm_key.text().strip()
        if key:
            self.asr_key.setText(key)
            self._set_test_state(self.asr_test_pair, "idle", "已填入文本模型 API Key，可点击测试或保存。")
        else:
            self._set_test_state(self.asr_test_pair, "err", "文本/视觉模型页尚未填写 API Key。")

    def _on_asr_type_changed(self) -> None:
        asr_type = str(self.asr_type.currentData())
        if asr_type == "aliyun_nls":
            self.asr_stack.setCurrentIndex(1)
            return
        self.asr_stack.setCurrentIndex(0)
        cur_model = self.asr_model.text().strip()
        if asr_type == "openai_chat_asr":
            self.asr_base.setPlaceholderText("https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1")
            if not cur_model or cur_model == "whisper-large-v3":
                self.asr_model.setText("qwen-audio-3.1-asr-flash")
        else:
            self.asr_base.setPlaceholderText("https://<endpoint>/v1")
            if not cur_model or cur_model == "qwen-audio-3.1-asr-flash":
                self.asr_model.setText("whisper-large-v3")

    def _test_asr(self) -> None:
        asr_type = str(self.asr_type.currentData())
        if asr_type == "aliyun_nls":
            entry: dict[str, Any] = {
                "type": "aliyun_nls",
                "app_key": self.nls_app_key.text().strip(),
                "access_key_id": self.nls_ak.text().strip(),
                "region": self.nls_region.text().strip() or "cn-shanghai",
                "timeout_s": min(60, self.asr_timeout.value()),
            }
            self._run_test(
                button=self.asr_test_btn,
                result_pair=self.asr_test_pair,
                task="asr",
                raw_entry=entry,
                secret_field="access_key_secret_ref",
                secret_value=self.nls_sk.text(),
            )
        else:
            entry = {
                "type": asr_type,
                "base_url": self.asr_base.text().strip(),
                "model": self.asr_model.text().strip(),
                "timeout_s": min(60, self.asr_timeout.value()),
            }
            self._run_test(
                button=self.asr_test_btn,
                result_pair=self.asr_test_pair,
                task="asr",
                raw_entry=entry,
                secret_field="api_key_ref",
                secret_value=self.asr_key.text(),
            )

    def _test_ocr(self) -> None:
        ocr_type = str(self.ocr_type.currentData())
        if ocr_type == "aliyun_ocr":
            entry: dict[str, Any] = {
                "type": "aliyun_ocr",
                "endpoint": self.ocr_endpoint.text().strip()
                or "https://ocr-api.cn-hangzhou.aliyuncs.com",
                "access_key_id": self.ocr_ak.text().strip(),
                "timeout_s": self.ocr_timeout.value(),
            }
            self._run_test(
                button=self.ocr_test_btn,
                result_pair=self.ocr_test_pair,
                task="ocr",
                raw_entry=entry,
                secret_field="access_key_secret_ref",
                secret_value=self.ocr_sk.text(),
            )
        else:
            self._run_test(
                button=self.ocr_test_btn,
                result_pair=self.ocr_test_pair,
                task="ocr",
                raw_entry={"type": "rapidocr", "timeout_s": self.ocr_timeout.value()},
            )

    def _stop_test_worker(self) -> None:
        if self._test_worker is not None and self._test_worker.isRunning():
            self._test_worker.wait(3000)

    def reject(self) -> None:
        self._stop_test_worker()
        super().reject()

    def closeEvent(self, event: QCloseEvent) -> None:
        self._stop_test_worker()
        event.accept()

    def _save(self) -> None:
        self._stop_test_worker()
        raw = config_io.read_raw()
        providers = raw.setdefault("providers", {})
        selection = raw.setdefault("selection", {})

        config_io.write_secret("llm", normalize_bearer_token(self.llm_key.text()))
        llm_entry = {
            "type": "openai_chat",
            "base_url": self.llm_base.text().strip(),
            "model": self.llm_model.text().strip(),
            "api_key_ref": config_io.secret_ref("llm"),
            "timeout_s": self.llm_timeout.value(),
            "enable_thinking": not self.llm_disable_thinking.isChecked(),
        }
        for task in ("vlm", "llm"):
            providers.setdefault(task, {})["default"] = dict(llm_entry)
            selection[task] = f"{task}.default"

        asr_type = str(self.asr_type.currentData())
        if asr_type == "aliyun_nls":
            config_io.write_secret("asr_secret", self.nls_sk.text())
            asr_entry: dict[str, Any] = {
                "type": "aliyun_nls",
                "app_key": self.nls_app_key.text().strip(),
                "access_key_id": self.nls_ak.text().strip(),
                "access_key_secret_ref": config_io.secret_ref("asr_secret"),
                "region": self.nls_region.text().strip() or "cn-shanghai",
                "timeout_s": self.asr_timeout.value(),
            }
        else:
            config_io.write_secret("asr", normalize_bearer_token(self.asr_key.text()))
            asr_entry = {
                "type": asr_type,
                "base_url": self.asr_base.text().strip(),
                "model": self.asr_model.text().strip(),
                "api_key_ref": config_io.secret_ref("asr"),
                "timeout_s": self.asr_timeout.value(),
            }
        providers.setdefault("asr", {})["default"] = asr_entry
        selection["asr"] = "asr.default"

        ocr_type = str(self.ocr_type.currentData())
        if ocr_type == "aliyun_ocr":
            config_io.write_secret("ocr_secret", self.ocr_sk.text())
            ocr_entry: dict[str, Any] = {
                "type": "aliyun_ocr",
                "endpoint": self.ocr_endpoint.text().strip()
                or "https://ocr-api.cn-hangzhou.aliyuncs.com",
                "access_key_id": self.ocr_ak.text().strip(),
                "access_key_secret_ref": config_io.secret_ref("ocr_secret"),
                "timeout_s": self.ocr_timeout.value(),
            }
        else:
            ocr_entry = {"type": "rapidocr", "timeout_s": self.ocr_timeout.value()}
        providers.setdefault("ocr", {})["default"] = ocr_entry
        selection["ocr"] = "ocr.default"

        config_io.save_raw(raw)
        self.accept()
