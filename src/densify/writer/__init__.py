"""写作模块：风格画像、提纲、分章写作、全文润色与 QA。"""

from densify.writer.draft import DraftBlock, SectionDraft, draft_article
from densify.writer.outline import ArticleOutline, OutlineSection, build_outline
from densify.writer.polish import PolishedArticle, PolishedBlock, PolishedSection, polish_article
from densify.writer.qa import evaluate_article
from densify.writer.style import (
    STYLE_PRESET_CHOICES,
    analyze_style_stats,
    build_style_profile,
    default_style_profile,
    preset_style_profile,
    resolve_style_for_genre,
)
from densify.writer.style_fetch import (
    extract_markdown_from_html,
    fetch_style_url,
    is_url,
    resolve_style_source,
)

__all__ = [
    "STYLE_PRESET_CHOICES",
    "ArticleOutline",
    "DraftBlock",
    "OutlineSection",
    "PolishedArticle",
    "PolishedBlock",
    "PolishedSection",
    "SectionDraft",
    "analyze_style_stats",
    "build_outline",
    "build_style_profile",
    "default_style_profile",
    "draft_article",
    "evaluate_article",
    "extract_markdown_from_html",
    "fetch_style_url",
    "is_url",
    "polish_article",
    "preset_style_profile",
    "resolve_style_for_genre",
    "resolve_style_source",
]
