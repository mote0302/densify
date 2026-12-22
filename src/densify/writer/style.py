"""风格画像：确定性文本统计 + LLM 语义提炼。"""

from __future__ import annotations

import re
import statistics
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from densify.core.errors import ProviderCallError
from densify.pipeline.cache import StageCache
from densify.prompts.registry import get_prompt
from densify.providers.base import LlmProvider

_SENTENCE_SPLIT_RE = re.compile(r"[。！？!?]+")
_HEADING_RE = re.compile(r"^\s{0,3}(#{1,4})\s+(.+)$", re.MULTILINE)


class ToneSpec(BaseModel):
    """语气评分（0-1）。"""

    formality: float = Field(default=0.6, ge=0.0, le=1.0)
    emotion: float = Field(default=0.3, ge=0.0, le=1.0)
    humor: float = Field(default=0.1, ge=0.0, le=1.0)
    assertiveness: float = Field(default=0.7, ge=0.0, le=1.0)


class StyleLlmResponse(BaseModel):
    """LLM 风格抽取输出 schema。"""

    name: str = "自定义风格"
    intro_pattern: str = "场景切入 + 结论前置"
    ending: str = "总结 + 行动建议"
    heading_style: str = "短句判断"
    rhetorical_devices: list[str] = Field(default_factory=list)
    tone: ToneSpec = Field(default_factory=ToneSpec)
    preferred_words: list[str] = Field(default_factory=list)
    forbidden_words: list[str] = Field(default_factory=list)
    excerpts: list[str] = Field(default_factory=list)


STYLE_PRESET_CHOICES: list[tuple[str, str]] = [
    ("自动匹配（推荐）", "auto"),
    ("生活游记 · 温暖真实", "travel_story"),
    ("轻松分享 · 俏皮好读", "vlog_lively"),
    ("深度随笔 · 清晰流畅", "wechat_essay"),
    ("技术科普 · 冷静克制", "tech_deep"),
]

MACHINE_FORBIDDEN_WORDS: list[str] = [
    "众所周知",
    "不得不说",
    "视频中",
    "本视频",
    "如上图所示",
    "按原片",
    "原片",
    "这组素材",
    "素材",
    "音频里",
    "画面中",
    "画面里",
    "这一帧",
    "作者补充",
    "作者注明",
    "仰拍",
    "构图",
    "上下颠倒",
    "倒置",
    "清单顺序",
]

_PRESET_DEFS: dict[str, dict[str, Any]] = {
    "travel_story": {
        "name": "生活游记-温暖真实",
        "structure": {
            "title_patterns": ["细节场景式", "故事线索式"],
            "section_count": [2, 5],
            "intro": {"length_chars": 90, "pattern": "具体生活切口或反差瞬间开篇，不列目录、不提原片或素材"},
            "section_length_chars": [220, 520],
            "ending": "轻盈收尾，留一个真实感叹或余韵，不说教",
            "heading_style": "有画面感的短句（不硬拼无关联场景）",
        },
        "syntax": {
            "avg_sentence_chars": 20.0,
            "median_sentence_chars": 18.0,
            "short_sentence_ratio": 0.48,
            "question_ratio": 0.10,
            "avg_paragraph_chars": 75.0,
            "rhetorical_devices": ["生活细节", "原话留声", "轻声反差"],
            "person": "第一人称（顺应作者设定）",
            "tense": "自然叙事时态",
        },
        "tone": {"formality": 0.25, "emotion": 0.65, "humor": 0.35, "assertiveness": 0.35},
        "formatting": {"uses_list": False, "uses_quote": True, "uses_bold": True, "paragraph_max_chars": 120},
    },
    "vlog_lively": {
        "name": "轻松分享-俏皮好读",
        "structure": {
            "title_patterns": ["口语反差式", "金句点题式"],
            "section_count": [2, 5],
            "intro": {"length_chars": 80, "pattern": "直接抛一个好玩瞬间或生活反差进场"},
            "section_length_chars": [200, 480],
            "ending": "轻松收口或留一个会心问题",
            "heading_style": "口语短句",
        },
        "syntax": {
            "avg_sentence_chars": 17.0,
            "median_sentence_chars": 15.0,
            "short_sentence_ratio": 0.55,
            "question_ratio": 0.14,
            "avg_paragraph_chars": 68.0,
            "rhetorical_devices": ["原话接梗", "短句节奏", "反差"],
            "person": "第一人称（顺应作者设定）",
            "tense": "自然口语叙事",
        },
        "tone": {"formality": 0.20, "emotion": 0.70, "humor": 0.60, "assertiveness": 0.40},
        "formatting": {"uses_list": False, "uses_quote": True, "uses_bold": True, "paragraph_max_chars": 110},
    },
    "wechat_essay": {
        "name": "深度随笔-清晰流畅",
        "structure": {
            "title_patterns": ["问题切入式", "观点递进式"],
            "section_count": [3, 5],
            "intro": {"length_chars": 100, "pattern": "具体场景切入 + 抛出现实思考"},
            "section_length_chars": [280, 580],
            "ending": "收束主旨，余韵克制",
            "heading_style": "凝练判断短句",
        },
        "syntax": {
            "avg_sentence_chars": 22.0,
            "median_sentence_chars": 20.0,
            "short_sentence_ratio": 0.40,
            "question_ratio": 0.10,
            "avg_paragraph_chars": 85.0,
            "rhetorical_devices": ["对比", "细节呼应"],
            "person": "第一人称或第三人称",
            "tense": "现在时",
        },
        "tone": {"formality": 0.45, "emotion": 0.45, "humor": 0.20, "assertiveness": 0.55},
        "formatting": {"uses_list": True, "uses_quote": True, "uses_bold": True, "paragraph_max_chars": 130},
    },
    "tech_deep": {
        "name": "知识科普-冷静克制",
        "structure": {
            "title_patterns": ["结论前置式", "问题拆解式"],
            "section_count": [3, 6],
            "intro": {"length_chars": 120, "pattern": "场景切入 + 结论前置"},
            "section_length_chars": [300, 600],
            "ending": "收束结论 + 行动建议",
            "heading_style": "短句判断",
        },
        "syntax": {
            "avg_sentence_chars": 24.0,
            "median_sentence_chars": 22.0,
            "short_sentence_ratio": 0.35,
            "question_ratio": 0.08,
            "avg_paragraph_chars": 90.0,
            "rhetorical_devices": ["对比", "数据锚点"],
            "person": "第一人称复数",
            "tense": "现在时",
        },
        "tone": {"formality": 0.60, "emotion": 0.30, "humor": 0.10, "assertiveness": 0.70},
        "formatting": {"uses_list": True, "uses_quote": True, "uses_bold": True, "paragraph_max_chars": 140},
    },
}


def preset_style_profile(preset: str = "tech_deep") -> dict[str, Any]:
    """根据预设键构造完整的公众号文风画像。"""
    key = preset if preset in _PRESET_DEFS else "tech_deep"
    spec = _PRESET_DEFS[key]
    return {
        "version": "style-1",
        "preset": key,
        "name": spec["name"],
        "source_count": 0,
        "structure": dict(spec["structure"]),
        "syntax": dict(spec["syntax"]),
        "tone": dict(spec["tone"]),
        "lexicon": {
            "preferred": [],
            "forbidden": list(MACHINE_FORBIDDEN_WORDS),
        },
        "formatting": dict(spec["formatting"]),
        "excerpts": [],
    }


def default_style_profile() -> dict[str, Any]:
    """未提供参考文章时的默认知识科普风格画像。"""
    return preset_style_profile("tech_deep")


def resolve_style_for_genre(
    style_profile: dict[str, Any],
    genre: str,
    style_preset: str = "auto",
) -> dict[str, Any]:
    """若未使用参考文章，则依据预设或内容体裁自动匹配最终文风。"""
    if int(style_profile.get("source_count") or 0) > 0:
        return style_profile
    chosen = style_preset if style_preset in _PRESET_DEFS else None
    if chosen is None:
        preset_in_profile = str(style_profile.get("preset") or "")
        if style_preset == "auto":
            genre_map = {
                "experience": "travel_story",
                "technical": "tech_deep",
                "general": "wechat_essay",
            }
            chosen = genre_map.get(genre, "wechat_essay")
        elif preset_in_profile in _PRESET_DEFS:
            chosen = preset_in_profile
        else:
            chosen = "tech_deep"
    return preset_style_profile(chosen)


def analyze_style_stats(text: str) -> dict[str, Any]:
    """对 Markdown 参考文章做确定性统计分析。"""
    headings = _HEADING_RE.findall(text)
    h2_count = sum(1 for hashes, _ in headings if len(hashes) == 2)
    section_count = max(3, min(8, h2_count)) if h2_count else 4

    paragraphs = [
        line.strip()
        for line in re.split(r"\r?\n\s*\r?\n", text)
        if line.strip() and not line.strip().startswith("#")
    ]
    para_lengths = [len(p) for p in paragraphs] or [80]

    raw_sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(text) if s.strip()]
    sent_lengths = [len(s) for s in raw_sentences] or [24]
    short_ratio = sum(1 for length in sent_lengths if length <= 15) / len(sent_lengths)
    questions = len(re.findall(r"[？?]", text))
    question_ratio = questions / max(1, len(raw_sentences))

    person = "第三人称"
    we_count = len(re.findall(r"我们|咱们", text))
    i_count = len(re.findall(r"(?<![自你他她])我(?![们])", text))
    you_count = len(re.findall(r"你|读者", text))
    if we_count >= max(i_count, you_count) and we_count > 0:
        person = "第一人称复数"
    elif i_count >= you_count and i_count > 0:
        person = "第一人称单数"
    elif you_count > 0:
        person = "第二人称"

    return {
        "section_count": [max(3, section_count - 1), min(8, section_count + 1)],
        "avg_sentence_chars": round(statistics.mean(sent_lengths), 1),
        "median_sentence_chars": round(statistics.median(sent_lengths), 1),
        "short_sentence_ratio": round(short_ratio, 3),
        "question_ratio": round(question_ratio, 3),
        "avg_paragraph_chars": round(statistics.mean(para_lengths), 1),
        "uses_list": bool(re.search(r"^\s*[-*+]\s+", text, re.MULTILINE)),
        "uses_quote": bool(re.search(r"^\s*>\s+", text, re.MULTILINE)),
        "uses_bold": "**" in text,
        "person": person,
        "intro_length": min(220, max(60, para_lengths[0])) if para_lengths else 120,
    }


async def build_style_profile(
    style_path: Path | None,
    llm: LlmProvider,
    *,
    preset: str = "auto",
    cache: StageCache | None = None,
    cache_identity: str = "",
) -> dict[str, Any]:
    """从 Markdown 参考文章构建结构化风格画像（支持缓存与预设/按体裁自动匹配）。"""
    if style_path is None or not style_path.is_file():
        if preset in _PRESET_DEFS:
            return preset_style_profile(preset)
        profile = default_style_profile()
        profile["preset"] = "auto"
        return profile

    raw_text = style_path.read_text(encoding="utf-8", errors="replace").strip()
    if not raw_text:
        if preset in _PRESET_DEFS:
            return preset_style_profile(preset)
        profile = default_style_profile()
        profile["preset"] = "auto"
        return profile

    sample_text = raw_text[:16000]
    stats = analyze_style_stats(raw_text)
    prompt_spec = get_prompt("style")

    parsed: StyleLlmResponse | None = None
    cache_key = ""
    if cache is not None:
        cache_key = cache.make_key("style", cache_identity, prompt_spec.digest, sample_text)
        cached = cache.get("style", cache_key)
        if isinstance(cached, dict):
            parsed = StyleLlmResponse.model_validate(cached)

    if parsed is None:
        try:
            parsed = await llm.complete_json(
                system=prompt_spec.text,
                user=f"参考文章（Markdown）：\n{sample_text}",
                schema=StyleLlmResponse,
                temperature=0.2,
            )
            if cache is not None and cache_key:
                cache.put("style", cache_key, parsed.model_dump())
        except ProviderCallError:
            parsed = StyleLlmResponse(
                name=style_path.stem,
                excerpts=[raw_text[:220]],
            )

    forbidden = list(
        dict.fromkeys(
            [
                *parsed.forbidden_words,
                "视频中",
                "本视频",
                "如上图所示",
                "原片",
                "素材",
                "作者补充",
            ]
        )
    )
    profile = default_style_profile()
    profile.update(
        {
            "preset": "reference",
            "name": parsed.name,
            "source_count": 1,
            "structure": {
                "title_patterns": ["结论前置式", "对比式"],
                "section_count": stats["section_count"],
                "intro": {"length_chars": stats["intro_length"], "pattern": parsed.intro_pattern},
                "section_length_chars": [300, 700],
                "ending": parsed.ending,
                "heading_style": parsed.heading_style,
            },
            "syntax": {
                "avg_sentence_chars": stats["avg_sentence_chars"],
                "median_sentence_chars": stats["median_sentence_chars"],
                "short_sentence_ratio": stats["short_sentence_ratio"],
                "question_ratio": stats["question_ratio"],
                "avg_paragraph_chars": stats["avg_paragraph_chars"],
                "rhetorical_devices": parsed.rhetorical_devices,
                "person": stats["person"],
                "tense": "现在时",
            },
            "tone": parsed.tone.model_dump(),
            "lexicon": {
                "preferred": parsed.preferred_words,
                "forbidden": forbidden,
            },
            "formatting": {
                "uses_list": stats["uses_list"],
                "uses_quote": stats["uses_quote"],
                "uses_bold": stats["uses_bold"],
                "paragraph_max_chars": max(100, min(260, round(stats["avg_paragraph_chars"] * 1.4))),
            },
            "excerpts": [item.strip()[:260] for item in parsed.excerpts[:4] if item.strip()],
        }
    )
    return profile
