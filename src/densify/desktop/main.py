"""Densify 桌面入口。"""

from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from densify.desktop.theme import apply_theme
from densify.desktop.window import MainWindow


def main() -> int:
    """启动桌面单进程应用并挂载浅色工作台主题。"""
    app = QApplication(sys.argv)
    app.setApplicationName("Densify")
    app.setApplicationDisplayName("Densify")
    apply_theme(app)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
