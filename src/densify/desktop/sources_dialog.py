"""原片目录扫描、顺序调整和纳入范围确认。"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from densify.media.sources import Source, preview_bytes, scan_directory


class _Scanner(QThread):
    progress = Signal(str)

    def __init__(self, root: Path, parent: QWidget) -> None:
        super().__init__(parent)
        self.root = root
        self.items: list[Source] = []
        self.error = ""
        self.previews: dict[str, bytes] = {}

    def run(self) -> None:
        """在后台探测媒体并读取内容指纹。"""
        try:
            self.items = scan_directory(
                self.root,
                cancelled=self.isInterruptionRequested,
                progress=lambda n, total, p: self.progress.emit(f"扫描 {n}/{total}　{p.name}"),
            )
            for index, item in enumerate(self.items, 1):
                if self.isInterruptionRequested():
                    break
                if item.included:
                    self.progress.emit(f"读取缩略图 {index}/{len(self.items)}")
                    self.previews[item.source_id] = preview_bytes(item)
        except Exception as exc:
            self.error = str(exc)


class SourcesDialog(QDialog):
    """对原片清单副本编辑，取消时不影响上次确认的顺序。"""

    def __init__(
        self, root: Path, existing: list[Source], parent: QWidget | None = None, icons: dict[str, QIcon] | None = None
    ) -> None:
        super().__init__(parent)
        self.root = root
        self.items = deepcopy(existing)
        self.scanner: _Scanner | None = None
        self.closing = False
        self.icons: dict[str, QIcon] = icons or {}
        self.setWindowTitle("整理原片 · 一组素材生成一篇文章")
        self.resize(960, 560)
        layout = QVBoxLayout(self)
        title = QLabel(str(root))
        title.setTextFormat(Qt.TextFormat.PlainText)
        title.setWordWrap(True)
        title.setObjectName("cardTitle")
        layout.addWidget(title)
        layout.addWidget(QLabel("仅当前目录 · 按本机时区显示 · 悬停查看原始时间 · 缺时间的片段排在末尾"))
        self.table = QTableWidget(0, 5)
        self.table.setIconSize(QSize(90, 50))
        self.table.verticalHeader().setDefaultSectionSize(56)
        self.table.setHorizontalHeaderLabels(["使用", "视频文件", "时长", "拍摄时间", "依据与提示"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Interactive)
        header.resizeSection(4, 250)
        self.table.itemChanged.connect(self._check)
        self.table.itemSelectionChanged.connect(self._summary)
        layout.addWidget(self.table)
        controls = QHBoxLayout()
        self.up, self.down, self.confirm, self.sort, self.reload = [
            QPushButton(t) for t in ("↑ 上移", "↓ 下移", "确认位置", "恢复时间排序", "重新扫描")
        ]
        self.up.clicked.connect(lambda: self._move(-1))
        self.down.clicked.connect(lambda: self._move(1))
        self.confirm.clicked.connect(self._confirm)
        self.sort.clicked.connect(self._sort)
        self.reload.clicked.connect(self._scan)
        for b in (self.up, self.down, self.confirm, self.sort, self.reload):
            b.setObjectName("secondaryButton")
            controls.addWidget(b)
        controls.addStretch()
        layout.addLayout(controls)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addWidget(QLabel("按表格顺序逐条识别。时间存疑可以跳过确认。模型用量随素材时长和片数增加。"))
        footer = QHBoxLayout()
        footer.addStretch()
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        self.ok = QPushButton("使用当前顺序")
        self.ok.setObjectName("primaryButton")
        self.ok.clicked.connect(self.accept)
        self.ok.setDefault(True)
        footer.addWidget(cancel)
        footer.addWidget(self.ok)
        layout.addLayout(footer)
        if self.items:
            self._render()
        else:
            self._scan()

    def _scan(self) -> None:
        self.scanner = _Scanner(self.root, self)
        self.scanner.progress.connect(self.status.setText)
        self.scanner.finished.connect(self._done)
        self.status.setText("正在读取原片目录…")
        self.table.setEnabled(False)
        self._summary()
        self.scanner.start()

    def _done(self) -> None:
        assert self.scanner is not None
        scanner, self.scanner = self.scanner, None
        scanner.deleteLater()
        if self.closing:
            super().reject()
            return
        self.table.setEnabled(True)
        self.items = scanner.items
        self.icons = {}
        for digest, data in scanner.previews.items():
            pixmap = QPixmap()
            if data and pixmap.loadFromData(data):
                self.icons[digest] = QIcon(pixmap)
        self._render()
        if scanner.error:
            self.status.setText(scanner.error)

    def reject(self) -> None:
        """扫描期间先请求中断，线程退出后关闭窗口。"""
        if self.scanner is not None:
            self.closing = True
            self.scanner.requestInterruption()
            self.status.setText("正在停止扫描…")
            return
        super().reject()

    def _render(self, row: int = 0) -> None:
        table = self.table
        table.blockSignals(True)
        table.setRowCount(len(self.items))
        for i, item in enumerate(self.items):
            stamp = (
                datetime.fromtimestamp(item.captured_ms / 1000).strftime("%Y-%m-%d %H:%M:%S")
                if item.captured_ms is not None
                else "时间未知"
            )
            info = {"filename": "文件名推断", "creation_time": "创建时间", "": "无拍摄时间"}.get(
                item.time_source, "拍摄日期"
            )
            if item.assumed_zone:
                info += " · 假定本机时区"
            if item.time_conflict:
                info += " · 时间重叠"
            if item.uncertain:
                info += " · 已确认位置" if item.confirmed else " · 待核对"
            if item.duplicate_of:
                info = "重复于 " + item.duplicate_of
            if item.error:
                info = item.error
            for col, value in enumerate(("", Path(item.path).name, f"{item.duration_ms / 1000:.1f} 秒", stamp, info)):
                cell = QTableWidgetItem(value)
                cell.setToolTip(item.path if col == 1 else (item.time_raw if col == 3 and item.time_raw else value))
                if col == 1 and item.source_id in self.icons:
                    cell.setIcon(self.icons[item.source_id])
                if col == 0:
                    cell.setCheckState(Qt.CheckState.Checked if item.included else Qt.CheckState.Unchecked)
                if item.error:
                    cell.setFlags(Qt.ItemFlag.NoItemFlags)
                elif col == 4 and (item.duplicate_of or (item.uncertain and not item.confirmed)):
                    cell.setForeground(Qt.GlobalColor.darkYellow)
                table.setItem(i, col, cell)
        if self.items:
            table.setCurrentCell(row, 1)
        table.blockSignals(False)
        self._summary()

    def _summary(self) -> None:
        row = self.table.currentRow()
        busy = self.scanner is not None
        valid = not busy and 0 <= row < len(self.items)
        self.up.setEnabled(valid and row > 0)
        self.down.setEnabled(valid and row < len(self.items) - 1)
        self.confirm.setEnabled(valid and self.items[row].uncertain and self.items[row].included)
        self.confirm.setText("撤销确认" if valid and self.items[row].confirmed else "确认位置")
        self.sort.setEnabled(not busy and bool(self.items))
        self.reload.setEnabled(not busy)
        selected = [x for x in self.items if x.included]
        self.ok.setEnabled(not busy and bool(selected))
        if busy:
            return
        minutes = sum(x.duration_ms for x in selected) / 60000
        unsure = sum(x.uncertain and not x.confirmed for x in selected)
        failed = sum(bool(x.error) for x in self.items)
        self.status.setText(
            f"已选 {len(selected)} / {len(self.items)} 条 · {minutes:.1f} 分钟 · "
            f"{unsure} 条时间待核对 · {failed} 条不可用"
            if self.items
            else "本层没有可导入的视频。"
        )

    def _check(self, cell: QTableWidgetItem) -> None:
        if cell.column() != 0:
            return
        entry = self.items[cell.row()]
        entry.included = cell.checkState() == Qt.CheckState.Checked
        if entry.included:
            for index, other in enumerate(self.items):
                if other is not entry and other.source_id == entry.source_id:
                    other.included = False
                    self.table.blockSignals(True)
                    checkbox = self.table.item(index, 0)
                    if checkbox is not None:
                        checkbox.setCheckState(Qt.CheckState.Unchecked)
                    self.table.blockSignals(False)
        self._summary()

    def _move(self, delta: int) -> None:
        row = self.table.currentRow()
        target = row + delta
        if row < 0 or not 0 <= target < len(self.items):
            return
        self.items[row], self.items[target] = self.items[target], self.items[row]
        self.items[row].confirmed = self.items[target].confirmed = False
        self._render(target)

    def _confirm(self) -> None:
        row = self.table.currentRow()
        self.items[row].confirmed = not self.items[row].confirmed
        self._render(row)

    def _sort(self) -> None:
        self.items.sort(key=lambda x: x.sort_key)
        for item in self.items:
            item.confirmed = False
        self._render()
