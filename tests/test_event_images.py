"""事件配图与导出回归，全部使用合成图和虚构文字。"""

from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pydantic import ValidationError

from densify.assets.editor import ImageChoice, ImagePlan, edit_images
from densify.assets.select import image_candidates, place_images
from densify.export.wechat import export_article
from densify.pipeline.cache import StageCache


@pytest.fixture
def scene(tmp_path: Path) -> dict[str, Any]:
    """构造同章跨时间段、有清晰但不相关画面的稿件。"""
    frames, vision = [], []
    for index, description in enumerate(["孩子双手托着蜥蜴", "狐獴在岩石上抬头", "蜥蜴伸出舌头", "蜥蜴爬上树枝"]):
        path = tmp_path / f"{index}.jpg"
        Image.new("RGB", (180, 120), (100, index * 40, 50)).save(path)
        frames.append({"index": index, "path": str(path), "pts_ms": index * 1000, "phash": str(index) * 16})
        vision.append(
            {
                "index": index,
                "description": description,
                "importance": 1 if index == 1 else 0.75,
                "quality": "blurry" if index == 3 else "clear",
            }
        )
    facts = {
        "facts": [
            {
                "id": "f1",
                "status": "active",
                "claim": "蜥蜴伸出舌头",
                "start_ms": 0,
                "end_ms": 3200,
                "evidence": [{"frame_index": 0}, {"frame_index": 2}],
            },
            {
                "id": "f2",
                "status": "active",
                "claim": "千足虫爬上手腕",
                "start_ms": 0,
                "end_ms": 3500,
                "evidence": [{"kind": "speech"}],
            },
        ]
    }
    sections = [
        {
            "heading": "体验",
            "fact_ids": ["f1", "f2"],
            "blocks": [
                {"text": "孩子托着蜥蜴，蜥蜴伸出舌头。", "fact_ids": ["f1"]},
                {"text": "千足虫爬上手腕。", "fact_ids": ["f2"]},
            ],
        }
    ]
    return dict(frames=frames, vision=vision, facts=facts, ocr=[], sections=sections)


@pytest.mark.asyncio
async def test_group_order_and_evidence(scene: dict[str, Any], tmp_path: Path) -> None:
    candidates = image_candidates(**scene)
    assert {c["frame_index"] for c in candidates} == {0, 2}
    assert all(c["block_index"] == 0 for c in candidates)
    choices = [ImageChoice(candidate=i, caption=c["alt"], reason="动作清楚") for i, c in enumerate(candidates)]
    choices.sort(key=lambda c: candidates[c.candidate]["pts_ms"])

    class Mock:
        async def complete_json(self, **kwargs: Any) -> ImagePlan:
            return ImagePlan(
                images=[*choices, choices[0], ImageChoice(candidate=99, caption="孩子托着蜥蜴", reason="越界")]
            )

    selected, warnings = await edit_images(
        scene["sections"],
        candidates,
        Mock(),
        cache=StageCache(tmp_path / "cache"),
        identity="mock",
        check_cancel=lambda: None,
    )
    assert warnings and [s["frame_index"] for s in selected] == [0, 2]
    place_images(scene["sections"], selected)
    run = dict(scene, article={"sections": scene["sections"]})
    out = tmp_path / "output"
    manifest = export_article(run, out)
    assert [b["kind"] for b in manifest["blocks"]] == ["heading", "paragraph", "image", "image", "paragraph"]
    for name in ["article.md", "article.html"]:
        text = (out / name).read_text()
        assert text.index("孩子托着") < text.index("001.jpg") < text.index("002.jpg") < text.index("千足虫")
    assert all(img["score"] and img["fact_ids"] == ["f1"] for img in run["review"]["images"])
    assert not any(i["code"] == "IMAGE_REVIEW" for i in run["review"]["issues"])
    selected[0]["block_index"] = 1
    export_article(run, out)
    assert any("同段事件证据" in i["message"] for i in run["review"]["issues"])
    assert run["review"]["status"] == "needs_review"


def test_missing_score_and_legacy_caption(scene: dict[str, Any], tmp_path: Path) -> None:
    scene["sections"][0]["image_frame_indices"] = [0, 2]
    scene["vision"][0]["description"] = "一名身穿蓝白色上衣的人伸出双手托着一只浅色蜥蜴"
    run = dict(scene, article={"sections": scene["sections"]})
    result = export_article(run, tmp_path / "output")
    assert len(result["images"]) == 2
    assert not result["images"][0]["caption"]
    assert run["review"]["status"] == "needs_review"
    assert any("评分缺失" in i["message"] for i in run["review"]["issues"])


@pytest.mark.parametrize(
    "caption",
    [
        "一个穿蓝色衣服的人",
        "一名戴眼镜的女性双手托着",
        "红白上衣女孩伸手握住右侧的手",
        "粉紫马甲女孩转头",
        "孩子伸手看向",
        "图" * 21,
    ],
)
def test_invalid_caption(caption: str) -> None:
    with pytest.raises(ValidationError):
        ImageChoice(candidate=0, caption=caption, reason="测试")
