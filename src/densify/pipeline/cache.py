"""Stage 级内容哈希缓存（落盘于 .densify/cache/<namespace>/<key>.json）。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from densify.core.io import atomic_write_json


class StageCache:
    """基于内容哈希的确定性阶段缓存，避免断点续跑或调优时重复计费。"""

    def __init__(self, cache_root: Path) -> None:
        self.cache_root = cache_root

    @staticmethod
    def make_key(*parts: str | bytes) -> str:
        """对多个键片段做带长度前缀的 SHA-256 哈希，防止拼接歧义。"""
        hasher = hashlib.sha256()
        for part in parts:
            raw = part if isinstance(part, bytes) else part.encode("utf-8")
            hasher.update(len(raw).to_bytes(8, "big"))
            hasher.update(raw)
        return hasher.hexdigest()

    def _path(self, namespace: str, key: str) -> Path:
        return self.cache_root / namespace / f"{key}.json"

    def get(self, namespace: str, key: str) -> Any | None:
        """命中缓存返回反序列化对象，未命中或损坏返回 None。"""
        path = self._path(namespace, key)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None

    def put(self, namespace: str, key: str, value: Any) -> None:
        """原子写入缓存条目。"""
        atomic_write_json(self._path(namespace, key), value)
