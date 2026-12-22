"""桌面写作前看图补充。"""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


def _label(text: str, style: str = "") -> QLabel:
    label = QLabel(text)
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setWordWrap(True)
    if style:
        label.setObjectName(style)
    return label


class ClarifyDialog(QDialog):
    """全篇设定 + 单幕画面补充，关闭或全部跳过均不提交文字。"""

    def __init__(
        self,
        cards: list[dict[str, Any]],
        notice: str = "",
        parent: QWidget | None = None,
        *,
        default_topic: str = "",
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("写作前看图补充")
        self.resize(860, 760)
        self.fields: list[tuple[QLineEdit, QLineEdit]] = []
        self.cancelled = False
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.addWidget(_label("看图补充 · 全部可跳过", "cardTitle"))
        layout.addWidget(_label("填写的背景与人物称呼会自然贯穿全文，不会生硬写成“作者补充”。全部可跳过。"))
        if notice:
            layout.addWidget(_label(notice))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        body = QWidget()
        content = QVBoxLayout(body)
        content.setContentsMargins(0, 6, 8, 6)

        global_panel = QFrame()
        global_panel.setObjectName("subCard")
        global_layout = QVBoxLayout(global_panel)
        global_layout.setContentsMargins(14, 12, 14, 12)
        global_layout.setSpacing(8)
        global_layout.addWidget(_label("全篇设定（可选 · 贯穿全文）", "fieldLabel"))

        topic_row = QHBoxLayout()
        topic_row.setSpacing(10)
        topic_lbl = _label("时间/地点/主题", "hintLabel")
        topic_lbl.setFixedWidth(96)
        self.topic_edit = QLineEdit()
        self.topic_edit.setMaxLength(120)
        self.topic_edit.setPlaceholderText("时间、地点或主题，例如：2026年10月2日 · 唐山亲子出游")
        if default_topic:
            self.topic_edit.setText(default_topic)
        topic_row.addWidget(topic_lbl)
        topic_row.addWidget(self.topic_edit, 1)
        global_layout.addLayout(topic_row)

        char_row = QHBoxLayout()
        char_row.setSpacing(10)
        char_lbl = _label("同行人物称呼", "hintLabel")
        char_lbl.setFixedWidth(96)
        self.characters_edit = QLineEdit()
        self.characters_edit.setMaxLength(120)
        self.characters_edit.setPlaceholderText("全篇共用的称呼，例如：我（爸爸）、豆豆、苗苗、奶奶")
        char_row.addWidget(char_lbl)
        char_row.addWidget(self.characters_edit, 1)
        global_layout.addLayout(char_row)

        pov_row = QHBoxLayout()
        pov_row.setSpacing(10)
        pov_lbl = _label("文章叙述视角", "hintLabel")
        pov_lbl.setFixedWidth(96)
        self.pov_combo = QComboBox()
        self.pov_combo.addItems(["自动判断", "第一人称（我）", "第一人称复数（我们）", "第三人称叙述"])
        pov_row.addWidget(pov_lbl)
        pov_row.addWidget(self.pov_combo, 1)
        global_layout.addLayout(pov_row)

        self.topic_edit.textChanged.connect(self._count)
        self.characters_edit.textChanged.connect(self._count)
        self.pov_combo.currentIndexChanged.connect(self._count)
        content.addWidget(global_panel)
        for i, card in enumerate(cards):
            panel = QFrame()
            panel.setObjectName("card")
            row = QHBoxLayout(panel)
            row.setContentsMargins(14, 12, 14, 12)
            row.setSpacing(14)
            left = QVBoxLayout()
            image = QLabel()
            image.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pix = QPixmap(card["path"])
            if not pix.isNull():
                image.setPixmap(
                    pix.scaled(250, 140, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
            else:
                image.setText("画面不可用，可跳过")
            left.addWidget(image)
            seconds = card["source_pts_ms"] // 1000
            desc = _label(f"{card['filename'] or '原视频'} · {seconds // 60:02d}:{seconds % 60:02d}", "hintLabel")
            desc.setMaximumWidth(250)
            left.addWidget(desc)
            row.addLayout(left)
            right = QVBoxLayout()
            right.addWidget(_label(card["question"], "fieldLabel"))
            right.addWidget(_label(card["claim"], "hintLabel"))
            who = QLineEdit()
            who.setPlaceholderText("动作主体称呼（可空，多人时在下方说明）")
            who.setMaxLength(30)
            note = QLineEdit()
            note.setMaxLength(400)
            note.setPlaceholderText("场景、发生的事或当时的感受（可空）")
            self.fields.append((who, note))
            right.addWidget(who)
            right.addWidget(note)
            skip = QPushButton("跳过这题")
            skip.setObjectName("ghostButton")
            skip.clicked.connect(lambda checked=False, idx=i: self.skip(idx))
            who.textChanged.connect(self._count)
            note.textChanged.connect(self._count)
            right.addWidget(skip, 0, Qt.AlignmentFlag.AlignRight)
            row.addLayout(right, 1)
            content.addWidget(panel)
        self.context = QLineEdit()
        self.context.setMaxLength(600)
        self.context.setPlaceholderText("还有镜头外想写的事吗？全篇背景（可选）")
        content.addWidget(self.context)
        content.addStretch()
        scroll.setWidget(body)
        layout.addWidget(scroll)
        footer = QHBoxLayout()
        stop = QPushButton("取消任务")
        stop.clicked.connect(self._stop)
        footer.addWidget(stop)
        self.count = _label("")
        footer.addWidget(self.count)
        footer.addStretch()
        self.skip_all = QPushButton("全部跳过")
        self.skip_all.clicked.connect(self.reject)
        footer.addWidget(self.skip_all)
        submit = QPushButton("继续写作")
        submit.clicked.connect(self.accept)
        submit.setObjectName("primaryButton")
        footer.addWidget(submit)
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        layout.addLayout(footer)
        self.context.textChanged.connect(self._count)
        self._count()

    def skip(self, index: int) -> None:
        """清空单个问题的输入，不影响其他画面。"""
        who, note = self.fields[index]
        who.clear()
        note.clear()
        note.setPlaceholderText("已跳过，重新填写即可补充")

    def _stop(self) -> None:
        self.cancelled = True
        self.reject()

    def _count(self) -> None:
        has_global = bool(
            self.topic_edit.text().strip()
            or self.characters_edit.text().strip()
            or self.pov_combo.currentText() != "自动判断"
        )
        count = sum(bool(a.text().strip() or b.text().strip()) for a, b in self.fields)
        suffix = " · 已填全篇设定" if has_global else ""
        self.count.setText(f"已补充 {count}/{len(self.fields)}{suffix}")
        self.skip_all.setText(
            "清空并跳过" if count or has_global or self.context.text().strip() else "全部跳过"
        )

    def response(self) -> dict[str, Any]:
        """只提交用户明确确认的回答与全篇设定。"""
        if self.result() != QDialog.DialogCode.Accepted:
            return {}
        pov = self.pov_combo.currentText()
        return {
            "answers": {i: {"who": a.text(), "note": b.text()} for i, (a, b) in enumerate(self.fields)},
            "context": self.context.text(),
            "global": {
                "trip_or_topic": self.topic_edit.text().strip(),
                "characters": self.characters_edit.text().strip(),
                "pov": "" if pov == "自动判断" else pov,
            },
        }
