"""文章导出：Markdown + 微信内联 HTML + images + cover + manifest + review（原子替换目录）。"""

from __future__ import annotations

import html
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any
from uuid import uuid4

from densify.assets.select import (
    article_blocks,
    caption_problem,
    generate_cover,
    save_article_image,
    select_section_images,
)
from densify.core.errors import DensifyError
from densify.core.io import atomic_replace_dir
from densify.writer.qa import evaluate_article

WECHAT_STYLE = "font-size:16px;line-height:1.75;color:#333;letter-spacing:0.4px;word-break:break-word;"
_FORBIDDEN_TAGS_RE = re.compile(r"<\s*(script|iframe|video|audio|form)\b", re.IGNORECASE)


def export_article(run: dict[str, Any], output_dir: Path) -> dict[str, Any]:
    """把 run 的 article/frames/facts/timeline 原子导出到 ``output_dir``，返回 manifest。"""
    tmp_dir = output_dir.parent / f".{output_dir.name}.tmp-{uuid4().hex[:8]}"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    images_dir = tmp_dir / "images"
    images_dir.mkdir(exist_ok=True)

    try:
        article = dict(run.get("article") or {})
        title = str(article.get("title") or "未命名文章")
        dek = str(article.get("dek") or "")
        closing = str(article.get("closing") or "").strip()
        sections = [dict(sec) for sec in (article.get("sections") or [])]
        frames_list = list(run.get("frames") or [])
        frames = {int(item["index"]): item for item in frames_list}
        vision_list = list(run.get("vision") or [])
        vision = {int(item["index"]): item for item in vision_list}
        ocr_list = list(run.get("ocr") or [])
        facts = dict(run.get("facts") or {})
        timeline = dict(run.get("timeline") or {})

        image_warnings = list(article.get("asset_warnings", []))
        if not any("image_placements" in sec or sec.get("image_frame_indices") for sec in sections):
            select_section_images(sections, frames=frames_list, vision=vision_list, ocr=ocr_list, facts=facts)

        markdown_parts = [f"# {title}", ""]
        if dek:
            markdown_parts += [dek, ""]
        blocks: list[dict[str, Any]] = []
        image_entries: list[dict[str, Any]] = []
        used: set[int] = set()
        image_no = 1

        for sec_idx, section in enumerate(sections):
            heading = str(section.get("heading") or "").strip()
            sec_fact_ids = list(section.get("fact_ids") or [])
            if heading and (not section.get("events") or section.get("blocks")):
                markdown_parts += [f"## {heading}", ""]
                blocks.append(
                    {
                        "ord": len(blocks) + 1,
                        "kind": "heading",
                        "level": 2,
                        "text": heading,
                        "fact_ids": sec_fact_ids,
                    }
                )

            raw_blocks = article_blocks(section)
            placements = section.get("image_placements")
            if placements is None:
                # 兼容旧稿指定的图，不伪造评分和段落证据。
                placements = [
                    {"frame_index": idx, "block_index": len(raw_blocks) - 1, "low_confidence": True}
                    for idx in section.get("image_frame_indices", [])
                ]
            by_block: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for entry in placements:
                anchor = entry["block_index"]
                if not 0 <= anchor < len(raw_blocks):
                    image_warnings.append(f"第 {sec_idx + 1} 节配图找不到对应正文，已跳过")
                    continue
                by_block[anchor].append(entry)

            for block_idx, blk in enumerate(raw_blocks):
                kind = str(blk.get("kind") or "paragraph")
                blk_facts = list(blk.get("fact_ids") or [])
                if kind == "list":
                    items = [str(it).strip() for it in blk.get("items", []) if str(it).strip()]
                    if not items:
                        continue
                    for it in items:
                        markdown_parts.append(f"- {it}")
                    markdown_parts.append("")
                    blocks.append(
                        {
                            "ord": len(blocks) + 1,
                            "kind": "list",
                            "items": items,
                            "fact_ids": blk_facts,
                        }
                    )
                elif kind == "quote":
                    text = str(blk.get("text") or "").strip()
                    if not text:
                        continue
                    markdown_parts += [f"> {text}", ""]
                    blocks.append(
                        {
                            "ord": len(blocks) + 1,
                            "kind": "quote",
                            "text": text,
                            "fact_ids": blk_facts,
                        }
                    )
                else:
                    text = str(blk.get("text") or "").strip()
                    if not text:
                        continue
                    markdown_parts += [text, ""]
                    blocks.append(
                        {
                            "ord": len(blocks) + 1,
                            "kind": "paragraph",
                            "text": text,
                            "fact_ids": blk_facts,
                        }
                    )

                for scored in by_block[block_idx]:
                    index = int(scored["frame_index"])
                    if index in used or index not in frames or not Path(frames[index]["path"]).is_file():
                        image_warnings.append(f"配图帧 {index} 重复或丢失，已跳过")
                        continue
                    frame = frames[index]
                    used.add(index)
                    filename = f"{image_no:03d}.jpg"
                    out_w, out_h, img_sha = save_article_image(Path(frame["path"]), images_dir / filename)
                    description = str((vision.get(index) or {}).get("description") or "").strip()
                    caption = str(scored.get("caption") or "").strip()
                    if caption_problem(caption):
                        caption = ""
                    alt = description[:80] or caption
                    markdown_parts += [f"![{caption}](images/{filename})", ""]
                    source = {"frame_index": index, "pts_ms": frame.get("pts_ms")}
                    for key in ("source_id", "source_pts_ms", "source_frame_index"):
                        if key in frame:
                            source[key] = frame[key]
                    placement = {
                        "section_index": sec_idx,
                        "block_index": block_idx,
                        "fact_ids": scored.get("fact_ids", []),
                        "path": f"images/{filename}",
                        "caption": caption,
                    }
                    blocks.append({"ord": len(blocks) + 1, "kind": "image", **placement, "alt": alt, "source": source})
                    image_entries.append(
                        {
                            **placement,
                            **source,
                            "phash": frame.get("phash", ""),
                            "width": out_w,
                            "height": out_h,
                            "sha256": img_sha,
                            "score": scored.get("score"),
                            "reason": scored.get("reason"),
                            "match": scored.get("match"),
                            "low_confidence": scored.get("low_confidence", False) or scored.get("score") is None,
                        }
                    )
                    image_no += 1

        if closing:
            markdown_parts += [closing, ""]
            blocks.append(
                {
                    "ord": len(blocks) + 1,
                    "kind": "paragraph",
                    "role": "closing",
                    "text": closing,
                    "fact_ids": [],
                }
            )

        cover_info = generate_cover(frames_list, vision_list, tmp_dir / "cover.jpg")

        if cover_info:
            cover_frame = frames[cover_info["frame_index"]]
            if "source_id" in cover_frame:
                cover_info.update(source_id=cover_frame["source_id"], source_pts_ms=cover_frame["source_pts_ms"],
                                  source_frame_index=cover_frame["source_frame_index"], pts_ms=cover_frame["pts_ms"])

        markdown = "\n".join(markdown_parts).strip() + "\n"
        (tmp_dir / "article.md").write_text(markdown, encoding="utf-8")

        html_parts = [f'<section style="{WECHAT_STYLE}">']
        if dek:
            html_parts.append(
                f'<p style="margin:0 0 20px;font-size:16px;line-height:1.75;color:#333;">{html.escape(dek)}</p>'
            )
        for block in blocks:
            kind = block["kind"]
            if kind == "heading":
                html_parts.append(
                    '<h2 style="margin:36px 0 16px;font-size:20px;line-height:1.4;font-weight:600;'
                    'color:#111;border-left:4px solid #07C160;padding-left:10px;">'
                    f"{html.escape(str(block['text']))}</h2>"
                )
            elif kind == "paragraph":
                html_parts.append(
                    '<p style="margin:0 0 20px;font-size:16px;line-height:1.75;color:#333;">'
                    f"{html.escape(str(block['text']))}</p>"
                )
            elif kind == "quote":
                html_parts.append(
                    '<section style="margin:24px 0;padding:14px 16px;'
                    'background:#f7f7f7;border-left:3px solid #d9d9d9;">'
                    '<p style="margin:0;font-size:15px;line-height:1.75;color:#555;">'
                    f"{html.escape(str(block['text']))}</p></section>"
                )
            elif kind == "list":
                lis = "".join(
                    '<li style="margin:0 0 8px;font-size:16px;line-height:1.75;color:#333;">'
                    f"{html.escape(str(it))}</li>"
                    for it in block.get("items", [])
                )
                html_parts.append(f'<ul style="margin:0 0 20px;padding-left:22px;">{lis}</ul>')
            elif kind == "image":
                caption_html = ""
                if block["caption"]:
                    caption_html = (
                        '<p style="margin:8px 0 0;font-size:13px;line-height:1.6;color:#999;text-align:center;">'
                        f'{html.escape(str(block["caption"]))}</p>'
                    )
                alt_html = html.escape(str(block.get("alt") or block["caption"]))
                html_parts.append(
                    '<section style="margin:24px 0;">'
                    f'<img src="{html.escape(str(block["path"]))}" alt="{alt_html}" '
                    'style="width:100%;height:auto;display:block;border-radius:4px;" />'
                    f"{caption_html}</section>"
                )
        html_parts.append("</section>")
        article_html = "\n".join(html_parts)
        if _FORBIDDEN_TAGS_RE.search(article_html):
            raise DensifyError("导出 HTML 含有禁用标签", code="EXPORT_UNSAFE_HTML")
        (tmp_dir / "article.html").write_text(article_html, encoding="utf-8")

        manifest = {
            "version": "manifest-1",
            "title": title,
            "dek": dek,
            "blocks": blocks,
            "images": image_entries,
            "cover": cover_info,
        }
        (tmp_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        style_text = ""
        style_path = run.get("style_path")
        if style_path and Path(str(style_path)).is_file():
            style_text = Path(str(style_path)).read_text(encoding="utf-8", errors="replace")[:16000]

        review = evaluate_article(
            article={**article,"title":title,"dek":dek,"sections":sections},
            facts=facts,
            timeline=timeline,
            images=image_entries,
            frames=frames_list,
            transcript=list(run.get("transcript") or []),
            vision=vision_list,
            ocr=ocr_list,
            style_text=style_text,
            brief=str(run.get("brief") or ""),
            clarifications=run.get("clarifications"),
            warnings=[*list(run.get("warnings") or []), *image_warnings],
        )
        (tmp_dir / "review.json").write_text(json.dumps(review, ensure_ascii=False, indent=2), encoding="utf-8")
        run["review"] = review

        atomic_replace_dir(tmp_dir, output_dir)
        return manifest
    except BaseException:
        import shutil

        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
