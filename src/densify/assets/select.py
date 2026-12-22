"""配图选择、智能裁剪（横屏 16:9 / 竖屏 4:3）、封面（900×383）与去 EXIF 缩放。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from PIL import Image

from densify.fusion.timeline import char_bigram_jaccard
from densify.media.frames import hamming_distance


def _ocr_area_ratio(ocr_item: dict[str, Any] | None) -> float:
    if not ocr_item:
        return 0.0
    total = 0.0
    for block in ocr_item.get("blocks", []):
        bbox = block.get("bbox") or (0, 0, 0, 0)
        if len(bbox) == 4:
            total += max(0.0, float(bbox[2])) * max(0.0, float(bbox[3]))
    return min(1.0, total)


def _center_crop_ratio(image: Image.Image, target_ratio: float) -> Image.Image:
    width, height = image.size
    if width <= 0 or height <= 0:
        return image
    cur_ratio = width / height
    if abs(cur_ratio - target_ratio) < 0.02:
        return image
    if cur_ratio > target_ratio:
        new_w = max(1, round(height * target_ratio))
        left = max(0, (width - new_w) // 2)
        return image.crop((left, 0, left + new_w, height))
    new_h = max(1, round(width / target_ratio))
    top = max(0, (height - new_h) // 2)
    return image.crop((0, top, width, top + new_h))


def save_article_image(source: Path, target: Path, *, max_width: int = 1080) -> tuple[int, int, str]:
    """按横屏 16:9 / 竖屏 4:3 居中裁剪并缩放保存（去 EXIF），返回 ``(width, height, sha256)``。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as opened:
        rgb = opened.convert("RGB")
        target_ratio = 16.0 / 9.0 if rgb.width >= rgb.height else 4.0 / 3.0
        cropped = _center_crop_ratio(rgb, target_ratio)
        if cropped.width > max_width:
            height = max(1, round(cropped.height * max_width / cropped.width))
            cropped = cropped.resize((max_width, height), Image.Resampling.LANCZOS)
        cropped.save(target, "JPEG", quality=85, optimize=True)
        size = cropped.size
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    return size[0], size[1], digest


def generate_cover(
    frames: list[dict[str, Any]],
    vision: list[dict[str, Any]],
    target: Path,
) -> dict[str, Any] | None:
    """从高重要度清晰帧生成 2.35:1（900×383）微信封面图。"""
    if not frames:
        return None
    vision_map = {int(item["index"]): item for item in vision}
    candidates = [frame for frame in frames if Path(str(frame["path"])).is_file()]
    if not candidates:
        return None

    def _rank(frame: dict[str, Any]) -> tuple[int, float, float]:
        vis = vision_map.get(int(frame["index"])) or {}
        is_clear = 1 if vis.get("quality", "clear") == "clear" else 0
        imp = float(vis.get("importance", 0.5))
        sharp = float(frame.get("sharpness", 0.0))
        return (is_clear, imp, sharp)

    best = max(candidates, key=_rank)
    target.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(Path(str(best["path"]))) as opened:
        rgb = opened.convert("RGB")
        cropped = _center_crop_ratio(rgb, 900.0 / 383.0)
        cover = cropped.resize((900, 383), Image.Resampling.LANCZOS)
        cover.save(target, "JPEG", quality=85, optimize=True)

    return {
        "path": target.name,
        "width": 900,
        "height": 383,
        "frame_index": int(best["index"]),
        "source_pts_ms": int(best.get("pts_ms", 0)),
        "sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
    }


Record = dict[str, Any]


def article_blocks(section: Record) -> list[Record]:
    """统一新稿的块和旧稿的段落序号，供选图、导出和审核共用。"""
    return list(
        section.get("blocks")
        or [
            {"kind": "paragraph", "text": text, "fact_ids": section.get("fact_ids", [])}
            for text in section.get("paragraphs", [])
        ]
    )


def _terms(text: str) -> set[str]:
    """过滤与具体事件无关的常见画面描述。"""
    words = re.findall(r"[\w]+", text.lower())
    return {word[i : i + 2] for word in words for i in range(len(word) - 1)} - {
        "一名",
        "一个",
        "有人",
        "一只",
        "一条",
        "女孩",
        "孩子",
        "小朋",
        "朋友",
        "旁边",
        "画面",
        "镜头",
        "蓝色",
        "上衣",
        "穿着",
        "背景",
        "手上",
        "看到",
        "正在",
        "个人",
        "还有",
        "我们",
        "他们",
        "这里",
    }


def event_match(block: Record, fact: Record, frame: Record, vis: Record) -> str:
    """仅接受同一事实的直接帧，或事实区间内与正文共享主题的画面。"""
    if fact.get("status", "active") != "active" or fact["id"] not in block.get("fact_ids", []):
        return ""
    if frame.get("source_id") and not any(
        e.get("source_id") == frame["source_id"] for e in fact.get("evidence", [])
    ):
        return ""
    direct = any(e.get("frame_index") == frame["index"] for e in fact.get("evidence", []))
    if not direct and not int(fact["start_ms"]) <= int(frame["pts_ms"]) <= int(fact["end_ms"]):
        return ""
    text = str(block.get("text", "")) + " ".join(block.get("items", []))
    description = str(vis.get("description", ""))
    if not description.strip():
        return ""
    topic = _terms(text) & _terms(description)
    if direct:
        return "direct" if topic else ""
    entities = " ".join(fact.get("entities", []))
    if topic & _terms(str(fact.get("claim", "")) + " " + entities):
        return "interval"
    return ""


def image_candidates(
    sections: list[Record], *, frames: list[Record], vision: list[Record], ocr: list[Record], facts: Record
) -> list[Record]:
    """按正文块生成候选集，先匹配事实，再比较瞬间表现力和画质。"""
    fact_map = {item["id"]: item for item in facts.get("facts", [])}
    vision_map = {item["index"]: item for item in vision}
    ocr_map = {item["index"]: item for item in ocr}
    usable = [
        f
        for f in frames
        if vision_map.get(f["index"], {}).get("quality") == "clear"
        and 0.03 <= float(f.get("luma", 0.5)) <= 0.97
        and _ocr_area_ratio(ocr_map.get(f["index"])) <= 0.4
        and Path(f["path"]).is_file()
    ]
    candidates: list[Record] = []
    for si, section in enumerate(sections):
        for bi, block in enumerate(article_blocks(section)):
            text = str(block.get("text", "")) + " ".join(block.get("items", []))
            if not text.strip():
                continue
            pool: list[Record] = []
            refs = [fact_map[fid] for fid in block.get("fact_ids", []) if fid in fact_map]
            for frame in usable:
                idx = frame["index"]
                vis = vision_map[idx]
                matches = {f["id"]: event_match(block, f, frame, vis) for f in refs}
                ids = [fid for fid, kind in matches.items() if kind]
                if not ids:
                    continue
                direct = "direct" in matches.values()
                desc = vis["description"]
                relevance = char_bigram_jaccard(desc, text)
                score = (0.30 if direct else 0.15) + 0.30 * min(1, relevance * 4)
                score += 0.25 * float(vis.get("importance", 0.5)) + 0.15 * float(frame.get("sharpness", 0.5))
                pool.append(
                    {
                        "section_index": si,
                        "block_index": bi,
                        "frame_index": idx,
                        "pts_ms": frame["pts_ms"],
                        "fact_ids": ids,
                        "match": "direct" if direct else "interval",
                        "phash": frame.get("phash", ""),
                        "alt": desc,
                        "actions": vis.get("actions", []),
                        "score": round(min(1, score), 3),
                        "low_confidence": score < 0.35,
                    }
                )
            # 先让各事实都有代表帧，避免大量相似帧挤掉同段的另一个动作。
            pool.sort(key=lambda x: -x["score"])
            chosen: list[Record] = []
            seen: set[str] = set()
            for first_pass in (True, False):
                for item in pool:
                    if first_pass and seen.issuperset(item["fact_ids"]):
                        continue
                    if item in chosen or any(hamming_distance(item["phash"], p["phash"]) <= 8 for p in chosen):
                        continue
                    chosen.append(item)
                    seen.update(item["fact_ids"])
                    if len(chosen) == 5:
                        break
                if len(chosen) == 5:
                    break
            candidates.extend(chosen)
    return candidates


def caption_supported(caption: str, vis: Record) -> bool:
    """图注至少要与可见动作或对象共享实词，不能仅靠衣着指代。"""
    evidence = " ".join(
        [str(vis.get("description") or vis.get("alt") or ""), *vis.get("actions", []), *vis.get("objects", [])]
    )
    return bool(_terms(caption) & _terms(evidence))


def caption_problem(caption: str) -> bool:
    """拒绝空白、机械截断、服装代称及不安全的 Markdown 图注。"""
    return (
        not caption.strip()
        or len(caption) > 20
        or bool(
            re.search(
                r"[\[\]<>\r\n]|(?:托着|拿着|看向|伸向|穿着|正在|一名|一个|一只|的|穿|和|在|，|、)$"
                r"|穿.{0,10}(?:衣|衫|袖|裙|恤|外套|马甲|背心)|一名.{0,8}的人"
                r"|(?:红白|蓝白|粉紫|深色|浅蓝|浅色|黑白|红|蓝|白|黑|粉|灰|紫)(?:拼色|色)?(?:上衣|外套|马甲|背心|T恤|短袖|长袖|衬衫|裤子)",
                caption,
            )
        )
    )


def place_images(sections: list[Record], selected: list[Record]) -> None:
    """将选图元数据完整写入正文，保留旧版索引供历史页使用。"""
    for si, section in enumerate(sections):
        assets = [p for p in selected if p["section_index"] == si]
        section["image_placements"] = assets
        section["image_frame_indices"] = [p["frame_index"] for p in assets]


def select_section_images(
    sections: list[Record], *, frames: list[Record], vision: list[Record], ocr: list[Record], facts: Record
) -> list[Record]:
    """兼容直接离线导出。仅使用已有完整短句，显式标记待核对。"""
    candidates = image_candidates(sections, frames=frames, vision=vision, ocr=ocr, facts=facts)
    selected: list[Record] = []
    used: set[tuple[int, int]] = set()
    for item in candidates:
        key = (item["section_index"], item["block_index"])
        caption = re.split(r"[。！？\n]", item["alt"])[0].strip()
        if key in used or caption_problem(caption):
            continue
        if any(
            p["frame_index"] == item["frame_index"] or hamming_distance(item["phash"], p["phash"]) <= 8
            for p in selected
        ):
            continue
        used.add(key)
        selected.append(dict(item, caption=caption, low_confidence=True, reason="离线导出，需核对原句"))
    place_images(sections, selected)
    return selected
