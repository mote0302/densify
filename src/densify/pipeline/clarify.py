"""从已识别事实生成可选问题，将作者补充限定到具体证据。"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from densify.assets.select import event_match
from densify.core.errors import ProviderCallError
from densify.media.frames import hamming_distance
from densify.pipeline.cache import StageCache
from densify.prompts import get_prompt
from densify.providers.base import LlmProvider

Record = dict[str, Any]
AskPictures = Callable[[list[Record], str], Awaitable[Record]]


class Question(BaseModel):
    """文本模型只能对给定的素材编号提问。"""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    candidate: int = Field(ge=0, strict=True)
    question: str = Field(min_length=3, max_length=100)


class Questions(BaseModel):
    """一屏最多三个可跳过的问题。"""

    questions: list[Question] = Field(max_length=3)


def candidates(facts: Record, frames: list[Record], vision: list[Record], sources: list[Record]) -> list[Record]:
    """挑选有明确事实、可见画面且互不近似的代表帧。"""
    visuals = {v["index"]: v for v in vision if v.get("quality") == "clear" and v.get("description")}
    usable = [f for f in frames if f["index"] in visuals and Path(f["path"]).is_file()]
    names = {s["source_id"]: Path(s["path"]).name for s in sources}
    pool: list[Record] = []
    for fact in sorted(facts.get("facts", []), key=lambda f: -float(f.get("importance", 0))):
        if fact.get("status") != "active":
            continue
        direct = {e.get("frame_index") for e in fact.get("evidence", [])}
        block = {"text": fact["claim"] + " " + " ".join(fact.get("entities", [])), "fact_ids": [fact["id"]]}
        choices = [f for f in usable if f["index"] in direct or event_match(block, fact, f, visuals[f["index"]])]
        if not choices:
            continue
        best = max(
            choices,
            key=lambda f: (f["index"] in direct, visuals[f["index"]].get("importance", 0), f.get("sharpness", 0)),
        )
        idx = best["index"]
        if any(
            (abs(p["pts_ms"] - best["pts_ms"]) < 4000 and p["source_id"] == best.get("source_id"))
            or hamming_distance(p["phash"], best.get("phash", "")) <= 8
            for p in pool
        ):
            continue
        pool.append(
            {
                "fact_id": fact["id"],
                "claim": fact["claim"],
                "description": visuals[idx]["description"],
                "frame_index": idx,
                "path": best["path"],
                "pts_ms": best["pts_ms"],
                "phash": best.get("phash", ""),
                "source_id": best.get("source_id"),
                "filename": names.get(best.get("source_id"), ""),
                "source_pts_ms": best.get("source_pts_ms", best["pts_ms"]),
            }
        )
        if len(pool) >= 24:
            break
    return sorted(pool, key=lambda p: p["pts_ms"])


async def plan_questions(
    pool: list[Record], brief: str, llm: LlmProvider, cache: StageCache, identity: str
) -> list[Record]:
    """只向文本模型提供候选事实与画面记录，本地解析编号后再加载图片。"""
    prompt = get_prompt("clarify")
    user = json.dumps(
        {
            "brief": brief,
            "candidates": [
                {"candidate": i, "fact": x["claim"], "visible": x["description"]} for i, x in enumerate(pool)
            ],
        },
        ensure_ascii=False,
    )
    key = cache.make_key(prompt.digest, identity, user)
    try:
        plan = Questions.model_validate(cache.get("clarify", key))
    except ValidationError:
        plan = await llm.complete_json(system=prompt.text, user=user, schema=Questions, temperature=0.1)
    indices = [q.candidate for q in plan.questions]
    if len(set(indices)) != len(indices) or any(i >= len(pool) for i in indices):
        raise ProviderCallError("看图问题引用了无效或重复画面")
    cache.put("clarify", key, plan.model_dump())
    return [dict(pool[q.candidate], question=q.question) for q in plan.questions]


def fixed_questions(pool: list[Record]) -> list[Record]:
    """提问服务不可用时，按时间分散展示固定问题。"""
    prompts = [
        "这一幕里，做这个动作的人怎么称呼？也可以只说发生了什么。",
        "这是在哪里，大家当时在做什么？",
        "这段经历里，有什么想特别写进文章的细节或感受？",
    ]
    return [dict(pool[i * len(pool) // min(3, len(pool))], question=q) for i, q in enumerate(prompts[: len(pool)])]


_DATE_PREFIX_RE = re.compile(r"^(\d{4})[-_年.](\d{1,2})[-_月.](\d{1,2})(?:日)?[_\-\s]*(.*)$")


def infer_source_hint(source_path: Path) -> str:
    """从目录名或视频文件名提取自然的时间与地点线索。"""
    raw = source_path.stem if (source_path.is_file() or source_path.suffix) else source_path.name
    clean = raw.strip()
    if not clean:
        return ""
    matched = _DATE_PREFIX_RE.match(clean)
    if matched:
        year, month, day, rest = matched.groups()
        date_part = f"{year}年{int(month)}月{int(day)}日"
        tail = rest.strip(" _-")
        return f"{date_part} · {tail}" if tail else date_part
    return re.sub(r"[_]+", " ", clean).strip()


def _split_character_tokens(text: str) -> list[str]:
    results: list[str] = []
    for piece in re.split(r"[、，,;；/()\（\）\s]+", text.strip()):
        piece = piece.strip()
        if not piece or piece == "自动判断":
            continue
        if len(piece) >= 3 and ("和" in piece or "与" in piece):
            sub_parts = [sub.strip() for sub in re.split(r"[和与]", piece) if sub.strip()]
            if len(sub_parts) > 1:
                results.extend(sub_parts)
                continue
        results.append(piece)
    return results


def extract_character_names(clarifications: Record | None) -> list[str]:
    """收集全篇设定与单幕回答中作者明确确认的人物称呼，保持顺序去重。"""
    if not clarifications:
        return []
    raw_items: list[str] = []
    global_cfg = clarifications.get("global")
    if isinstance(global_cfg, dict) and global_cfg.get("characters"):
        raw_items.extend(_split_character_tokens(str(global_cfg["characters"])))
    for answer in clarifications.get("answers", []) or []:
        who = str(answer.get("who") or "").strip()
        if who:
            raw_items.extend(_split_character_tokens(who))
    seen: list[str] = []
    for name in raw_items:
        if name not in seen:
            seen.append(name)
    return seen


def collect_answers(cards: list[Record], response: Record) -> Record:
    """回答按本地候选位置绑定，并保存可选全篇设定，空回答不变成事实。"""
    answers = []
    for i, card in enumerate(cards):
        item = response.get("answers", {}).get(i, {})
        who = str(item.get("who", "")).strip()[:30]
        note = str(item.get("note", "")).strip()[:400]
        if who or note:
            answers.append(
                {k: card[k] for k in ("fact_id", "frame_index", "source_id", "source_pts_ms", "question")}
                | {"who": who, "note": note}
            )
    result: Record = {"answers": answers, "context": str(response.get("context", "")).strip()[:600]}
    raw_global = response.get("global")
    if isinstance(raw_global, dict):
        trip = str(raw_global.get("trip_or_topic", "")).strip()[:120]
        chars = str(raw_global.get("characters", "")).strip()[:120]
        pov = str(raw_global.get("pov", "")).strip()[:40]
        if pov == "自动判断":
            pov = ""
        if trip or chars or pov:
            result["global"] = {"trip_or_topic": trip, "characters": chars, "pov": pov}
    return result


def global_brief_text(clarifications: Record | None, *, source_hint: str = "") -> str:
    """将全篇设定、背景补充与已确认人物整理成可贯穿全文的写作约束。"""
    data = clarifications or {}
    maybe_global = data.get("global")
    raw_global: dict[str, Any] = maybe_global if isinstance(maybe_global, dict) else {}
    topic = str(raw_global.get("trip_or_topic") or "").strip()
    characters = str(raw_global.get("characters") or "").strip()
    pov = str(raw_global.get("pov") or "").strip()
    context = str(data.get("context") or "").strip()
    names = extract_character_names(data)
    scene_notes = [
        f"{str(ans.get('who') or '').strip() or '相关人物'}：{str(ans.get('note') or '').strip()}"
        for ans in (data.get("answers") or [])
        if str(ans.get("note") or "").strip()
    ]

    lines: list[str] = []
    if topic:
        lines.append(f"全篇主题/时间地点：{topic}")
    elif source_hint:
        lines.append(f"素材时间地点线索：{source_hint}")
    if characters:
        lines.append(f"同行人物称呼：{characters}")
    elif names:
        lines.append(f"已确认人物称呼：{'、'.join(names)}")
    if pov:
        lines.append(f"叙述视角：{pov}")
    if context:
        lines.append(f"作者全篇补充背景：{context}")
    if scene_notes:
        lines.append(f"作者已确认的关键场景细节：{'；'.join(scene_notes)}")

    if characters or names or pov or topic or context or scene_notes:
        lines.append(
            "以上人物称呼、视角与背景由作者明确确认，请在全篇文章中自然沿用并保持人称一致；"
            "严禁在正文写出“作者补充”“作者注明”等字样。"
        )
    return "\n".join(lines)


def for_writing(facts: Record, clarifications: Record) -> Record:
    """不覆盖原始识别结论，另附作者说明。"""
    by_id = {answer["fact_id"]: answer for answer in clarifications.get("answers", [])}
    if not by_id:
        return facts
    records = []
    for fact in facts.get("facts", []):
        row = dict(fact)
        if fact["id"] in by_id:
            row["author_note"] = by_id[fact["id"]]
        records.append(row)
    return {**facts, "facts": records}


def note_text(fact: Record) -> str:
    """给提纲和逐章正文附带已确认的人物与背景说明。"""
    answer = fact.get("author_note")
    if not answer:
        return ""
    return (
        "（已确认细节："
        + json.dumps(
            {"人物": answer["who"], "说明": answer["note"]}, ensure_ascii=False
        )
        + "；请直接自然融入叙事，全篇可用）"
    )
