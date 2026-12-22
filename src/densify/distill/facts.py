"""事实抽取（distill）：分块提取原子事实、校验证据引用与时间边界、去重加权。"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from densify.fusion.timeline import char_bigram_jaccard, chunk_timeline_for_distill
from densify.pipeline.cache import StageCache
from densify.prompts.registry import get_prompt
from densify.providers.base import LlmProvider

_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?%?|[一二三四五六七八九十百千万亿两]+[%％]?")
_QUOTE_RE = re.compile(r"[「『“\"].+[」』”\"]")


class FactEvidence(BaseModel):
    """事实引用的原始证据。"""

    kind: str
    ref: str


class RawFact(BaseModel):
    """LLM 抽取的候选原子事实。"""

    claim: str
    fact_type: Literal["fact", "number", "quote", "event", "causal"] = "fact"
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    evidence: list[FactEvidence] = Field(default_factory=list)
    importance: float = Field(default=0.5, ge=0.0, le=1.0)
    entities: list[str] = Field(default_factory=list)


class RawEntity(BaseModel):
    """抽取出的实体。"""

    name: str
    type: str = "other"


class DistillResponse(BaseModel):
    """单块事实抽取返回 schema。"""

    facts: list[RawFact] = Field(default_factory=list)
    entities: list[RawEntity] = Field(default_factory=list)


def _score_importance(base: float, fact: RawFact, seen_entities: set[str]) -> float:
    score = base
    if _NUMBER_RE.search(fact.claim) or fact.fact_type == "number":
        score += 0.10
    if fact.fact_type == "quote" or _QUOTE_RE.search(fact.claim):
        score += 0.10
    if any(ent and ent not in seen_entities for ent in fact.entities):
        score += 0.05
    return round(max(0.0, min(1.0, score)), 3)


def _same_claim(first: str, second: str) -> bool:
    """高相似文本仍可能含不同测量结果、单位或否定结论。"""
    if first == second:
        return True
    if char_bigram_jaccard(first, second) <= 0.85:
        return False
    # 数值和关键方向不同的近似句分别保留，供提纲选择或对比。
    markers = r"[+-]?\d+(?:\.\d+)?\s*(?:[%％℃°]|[A-Za-z]+|毫秒|秒|分钟|小时|米|度|瓦)?|[不未无否增减少升降高低]"
    return re.findall(markers, first) == re.findall(markers, second) and _NUMBER_RE.findall(
        first
    ) == _NUMBER_RE.findall(second)


def _merge_evidence(existing: list[dict[str, Any]], extra: list[dict[str, Any]]) -> list[dict[str, Any]]:
    keys = {(item["kind"], item["ref"]) for item in existing}
    merged = list(existing)
    for item in extra:
        pair = (item["kind"], item["ref"])
        if pair not in keys:
            keys.add(pair)
            merged.append(item)
    return merged


async def extract_facts(
    timeline: dict[str, Any],
    llm: LlmProvider,
    *,
    brief: str = "",
    cache: StageCache | None = None,
    cache_identity: str = "",
    on_chunk_progress: Callable[[int, int], None] | None = None,
) -> dict[str, Any]:
    """从时间轴分块抽取可溯源的原子事实，执行证据校验与去重。"""
    chunks = chunk_timeline_for_distill(timeline, max_chars=2500)
    prompt_spec = get_prompt("distill")
    clean_brief = brief.strip()
    raw_candidates: list[dict[str, Any]] = []
    entity_map: dict[str, dict[str, Any]] = {}
    dropped_count = 0
    seen_entities: set[str] = set()
    prior_claims: list[str] = []
    warnings: list[str] = []

    total_chunks = len(chunks)
    for chunk_idx, chunk in enumerate(chunks, start=1):
        # 索引本块合法引用（同时接受 event id如 e0001 与源 ref如 v-0001/a-0001）。
        valid_refs: dict[str, dict[str, Any]] = {}
        for ev in chunk["events"]:
            valid_refs[str(ev["id"])] = ev
            valid_refs[str(ev["ref"])] = ev

        prior_text = "\n".join(f"- {c}" for c in prior_claims[-25:]) or "（无）"
        brief_prefix = (
            "用户补充背景与关注要点（仅作理解背景与纠偏专有名词参考，"
            f"事实仍须引用素材 evidence id）：\n{clean_brief}\n\n"
            if clean_brief
            else ""
        )
        user_prompt = (
            f"{brief_prefix}"
            f"已有事实摘要（避免重复抽取）：\n{prior_text}\n\n"
            f"本段素材（{chunk['start_ms']}-{chunk['end_ms']}ms）：\n{chunk['text']}"
        )

        if on_chunk_progress is not None:
            on_chunk_progress(chunk_idx, total_chunks)

        cache_key = ""
        cached: Any = None
        if cache is not None:
            key_parts = (
                ("distill", cache_identity, prompt_spec.digest, clean_brief, chunk["text"])
                if clean_brief
                else ("distill", cache_identity, prompt_spec.digest, chunk["text"])
            )
            cache_key = cache.make_key(*key_parts)
            cached = cache.get("distill", cache_key)

        if isinstance(cached, dict):
            parsed = DistillResponse.model_validate(cached)
        else:
            parsed = await llm.complete_json(
                system=prompt_spec.text,
                user=user_prompt,
                schema=DistillResponse,
                temperature=0.2,
            )
            if cache is not None and cache_key:
                cache.put("distill", cache_key, parsed.model_dump())

        for ent in parsed.entities:
            name = ent.name.strip()
            if name and name not in entity_map:
                entity_map[name] = {"name": name, "type": ent.type, "mentions": []}

        chunk_facts: list[dict[str, Any]] = []
        for raw in parsed.facts:
            claim = raw.claim.strip()
            if not claim:
                dropped_count += 1
                continue

            valid_evidence: list[dict[str, Any]] = []
            matched_events: list[dict[str, Any]] = []
            for ev_ref in raw.evidence:
                ev_obj = valid_refs.get(ev_ref.ref)
                if ev_obj is None:
                    continue
                matched_events.append(ev_obj)
                item: dict[str, Any] = {
                    "kind": ev_ref.kind or ev_obj["kind"],
                    "ref": str(ev_obj["id"]),
                    "source_ref": str(ev_obj["ref"]),
                    "start_ms": int(ev_obj["start_ms"]),
                    "end_ms": int(ev_obj["end_ms"]),
                }
                if "frame_index" in ev_obj:
                    item["frame_index"] = int(ev_obj["frame_index"])
                for key in ("source_id", "source_start_ms", "source_end_ms", "source_frame_index", "clip_order"):
                    if key in ev_obj:
                        item[key] = ev_obj[key]
                valid_evidence.append(item)

            if not valid_evidence:
                dropped_count += 1
                continue

            ev_min = min(int(ev["start_ms"]) for ev in matched_events)
            ev_max = max(int(ev["end_ms"]) for ev in matched_events)
            start_ms = max(ev_min, min(ev_max, int(raw.start_ms)))
            end_ms = max(start_ms, min(ev_max, int(raw.end_ms)))
            importance = _score_importance(float(raw.importance), raw, seen_entities)
            entities = [name.strip() for name in raw.entities if name.strip()]
            seen_entities.update(entities)
            for name in entities:
                entity_map.setdefault(name, {"name": name, "type": "other", "mentions": []})

            chunk_facts.append(
                {
                    "claim": claim,
                    "fact_type": raw.fact_type,
                    "start_ms": start_ms,
                    "end_ms": end_ms,
                    "evidence": valid_evidence,
                    "importance": importance,
                    "entities": entities,
                }
            )

        chunk_facts.sort(key=lambda item: float(item["importance"]), reverse=True)
        if len(chunk_facts) > 40:
            dropped_count += len(chunk_facts) - 40
            chunk_facts = chunk_facts[:40]
        for item in chunk_facts:
            prior_claims.append(str(item["claim"]))
        raw_candidates.extend(chunk_facts)

    # 跨块确定性去重（bigram Jaccard > 0.85 合并）。
    raw_candidates.sort(key=lambda item: (int(item["start_ms"]), -float(item["importance"])))
    facts: list[dict[str, Any]] = []
    active_indices: list[int] = []
    merged_count = 0

    for item in raw_candidates:
        dup_idx = next(
            (idx for idx in active_indices if _same_claim(facts[idx]["claim"], item["claim"])),
            None,
        )
        new_id = f"f{len(facts) + 1:04d}"
        if dup_idx is not None:
            keeper = facts[dup_idx]
            keeper["start_ms"] = min(int(keeper["start_ms"]), int(item["start_ms"]))
            keeper["end_ms"] = max(int(keeper["end_ms"]), int(item["end_ms"]))
            if len(item["claim"]) > len(keeper["claim"]):
                keeper["claim"] = item["claim"]
            keeper["evidence"] = _merge_evidence(keeper["evidence"], item["evidence"])
            keeper["importance"] = max(float(keeper["importance"]), float(item["importance"]))
            keeper["entities"] = list(dict.fromkeys([*keeper["entities"], *item["entities"]]))
            merged_count += 1
            facts.append(
                {
                    "id": new_id,
                    **item,
                    "status": "merged",
                    "merged_into": keeper["id"],
                }
            )
        else:
            facts.append(
                {
                    "id": new_id,
                    **item,
                    "status": "active",
                    "merged_into": None,
                }
            )
            active_indices.append(len(facts) - 1)

    for fact in facts:
        if fact["status"] != "active":
            continue
        for ent_name in fact["entities"]:
            if ent_name in entity_map and fact["id"] not in entity_map[ent_name]["mentions"]:
                entity_map[ent_name]["mentions"].append(fact["id"])

    active_count = sum(1 for item in facts if item["status"] == "active")
    if timeline.get("events") and active_count == 0:
        warnings.append("未能从时间轴抽取出有效事实（均因缺少有效引用或为空被过滤）")

    return {
        "version": "facts-1",
        "facts": facts,
        "entities": list(entity_map.values()),
        "stats": {
            "total": len(facts),
            "active": active_count,
            "merged": merged_count,
            "dropped": dropped_count,
        },
        "warnings": warnings,
    }
