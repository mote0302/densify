"""文章生成的内部 schema。"""

from __future__ import annotations

from pydantic import BaseModel, Field


class DraftSection(BaseModel):
    heading: str
    paragraphs: list[str] = Field(default_factory=list)
    image_frame_indices: list[int] = Field(default_factory=list)


class ArticleDraft(BaseModel):
    title: str
    dek: str = ""
    sections: list[DraftSection] = Field(default_factory=list)
