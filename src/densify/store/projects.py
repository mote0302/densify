"""本地项目注册表（~/.densify/projects.json）。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

REGISTRY = Path.home() / ".densify" / "projects.json"


class ProjectStore:
    """本地项目注册表，延迟创建目录以避免导入期副作用。"""

    def __init__(self, registry: Path | None = None) -> None:
        self.registry = registry if registry is not None else Path.home() / ".densify" / "projects.json"

    def _read(self) -> list[dict[str, Any]]:
        try:
            if not self.registry.exists():
                return []
            data = json.loads(self.registry.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (ValueError, OSError):
            return []

    def _write(self, items: list[dict[str, Any]]) -> None:
        self.registry.parent.mkdir(parents=True, exist_ok=True)
        self.registry.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")

    def list(self) -> list[dict[str, Any]]:
        """列出所有仍存在 ``project.json`` 的项目。"""
        items: list[dict[str, Any]] = []
        for entry in self._read():
            root = Path(entry.get("root_path", ""))
            project_file = root / "project.json"
            if project_file.exists():
                try:
                    items.append(json.loads(project_file.read_text(encoding="utf-8")))
                except ValueError:
                    continue
        return items

    def create(self, name: str, root_path: Path) -> dict[str, Any]:
        """创建项目目录并写入 ``project.json`` 与本地注册表。"""
        root_path = root_path.expanduser().resolve()
        root_path.mkdir(parents=True, exist_ok=True)
        project: dict[str, Any] = {
            "id": uuid4().hex[:12],
            "name": name.strip() or root_path.name,
            "root_path": str(root_path),
            "created_at": datetime.now(UTC).isoformat(),
        }
        (root_path / "project.json").write_text(json.dumps(project, ensure_ascii=False, indent=2), encoding="utf-8")
        items = [item for item in self._read() if item.get("id") != project["id"]]
        items.append({"id": project["id"], "root_path": str(root_path)})
        self._write(items)
        return project

    def get(self, project_id: str) -> dict[str, Any] | None:
        """按 ID 查询项目。"""
        for item in self.list():
            if item.get("id") == project_id:
                return item
        return None
