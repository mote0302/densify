"""从已匹配证据的候选帧中编排组图，模型只能引用本批候选。"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable
from itertools import groupby

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from densify.assets.select import Record, article_blocks, caption_problem, caption_supported
from densify.media.frames import hamming_distance
from densify.pipeline.cache import StageCache
from densify.prompts import get_prompt
from densify.providers.base import LlmProvider


class ImageChoice(BaseModel):
    """模型只填写候选编号、完整图注和选择依据。"""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    candidate: int = Field(ge=0, strict=True)
    caption: str = Field(min_length=1, max_length=20)
    reason: str = Field(min_length=1, max_length=120)

    @field_validator("caption")
    @classmethod
    def check_caption(cls, value: str) -> str:
        """图注残缺时触发 Provider 的一次结构修复。"""
        if caption_problem(value):
            raise ValueError("改为完整的主体与动作短句，去掉服装和方位描述")
        return value


class ImagePlan(BaseModel):
    """按阅读顺序排列的入选图。"""

    images: list[ImageChoice]


async def edit_images(
    sections: list[Record],
    candidates: list[Record],
    llm: LlmProvider,
    *,
    cache: StageCache,
    identity: str,
    check_cancel: Callable[[], None],
    known_characters: list[str] | None = None,
) -> tuple[list[Record], list[str]]:
    """按正文块分批审图，缓存有效方案，全篇去重。"""
    prompt = get_prompt("assets")
    selected: list[Record] = []
    allowed_global = set(known_characters or [])
    names = {
        x["author_note"]["who"]
        for x in candidates
        if x.get("author_note", {}).get("who") and x["author_note"]["who"] not in allowed_global
    }
    warnings: list[str] = []
    groups = [
        (key, list(items)) for key, items in groupby(candidates, lambda x: (x["section_index"], x["block_index"]))
    ]
    for offset in range(0, len(groups), 12):
        check_cancel()
        pool: list[Record] = []
        paragraphs: list[Record] = []
        for (si, bi), items in groups[offset : offset + 12]:
            block = article_blocks(sections[si])[bi]
            options = []
            for item in items:
                options.append(
                    {
                        "candidate": len(pool),
                        "author_note": item.get("author_note"),
                        "description": item["alt"][:300],
                        "actions": item["actions"][:6],
                        "pts_ms": item["pts_ms"],
                    }
                )
                pool.append(item)
            paragraphs.append(
                {
                    "heading": sections[si].get("heading", ""),
                    "text": (block.get("text", "") + " ".join(block.get("items", [])))[:600],
                    "options": options,
                }
            )
        payload: object = (
            {"known_characters": list(known_characters), "paragraphs": paragraphs}
            if known_characters
            else paragraphs
        )
        user = json.dumps(payload, ensure_ascii=False)
        key = cache.make_key(prompt.digest, identity, user)
        try:
            plan = ImagePlan.model_validate(cache.get("assets", key))
        except ValidationError:
            plan = await llm.complete_json(system=prompt.text, user=user, schema=ImagePlan, temperature=0.15)
        counts: Counter[tuple[int, int]] = Counter()
        rejected = False
        for choice in plan.images:
            if choice.candidate >= len(pool):
                rejected = True
                continue
            item = pool[choice.candidate]
            if any(name in choice.caption and name != item.get("author_note", {}).get("who") for name in names):
                rejected = True
                continue
            if not caption_supported(choice.caption, item):
                rejected = True
                continue
            anchor = (item["section_index"], item["block_index"])
            if counts[anchor] >= 2 or any(
                p["frame_index"] == item["frame_index"] or hamming_distance(item["phash"], p["phash"]) <= 8
                for p in selected
            ):
                continue
            selected.append(dict(item, caption=choice.caption, reason=choice.reason))
            counts[anchor] += 1
        if rejected:
            warnings.append("已移除候选编号无效或图注缺少画面依据的配图，请核对")
        else:
            cache.put("assets", key, plan.model_dump())
    return selected, warnings
