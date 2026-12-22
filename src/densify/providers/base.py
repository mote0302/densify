"""四类 provider 的协议与数据传输对象。

约定：
- 时间一律毫秒整数；
- provider 只负责单次请求/单块输入，长输入切块由 pipeline 负责；
- provider 不吞异常；错误归类与重试由上层统一处理。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, ConfigDict, Field

Task = Literal["asr", "ocr", "vlm", "llm"]
OcrMode = Literal["subtitle", "screen"]
FrameQuality = Literal["clear", "blurry", "dark", "transition"]

ModelT = TypeVar("ModelT", bound=BaseModel)


@dataclass(frozen=True, slots=True)
class ProviderCapability:
    """静态能力声明；由配置或实现类给出，不做运行期探测。"""

    languages: tuple[str, ...] = ("zh", "en")
    max_input_seconds: int | None = None
    supports_json_mode: bool = False
    supports_word_timestamps: bool = False


@dataclass(frozen=True, slots=True)
class WordTiming:
    """词级时间戳。"""

    start_ms: int
    end_ms: int
    text: str
    confidence: float | None = None


@dataclass(frozen=True, slots=True)
class AsrSegment:
    """一句转写结果；按 ``start_ms`` 升序，重叠不超过 100ms。"""

    start_ms: int
    end_ms: int
    text: str
    confidence: float | None = None
    words: list[WordTiming] | None = None


@dataclass(frozen=True, slots=True)
class OcrBlock:
    """一个文本块；bbox 归一化到 0–1 的 (x, y, w, h)。"""

    text: str
    bbox: tuple[float, float, float, float]
    confidence: float | None = None
    kind: Literal["subtitle", "screen_text", "title"] = "screen_text"


@dataclass(frozen=True, slots=True)
class FaceDetection:
    """一个人脸检测结果；bbox/landmarks 归一化到 0–1。"""

    bbox: tuple[float, float, float, float]
    score: float
    landmarks: tuple[tuple[float, float], ...] = ()
    feature: tuple[float, ...] | None = None


@dataclass(frozen=True, slots=True)
class VisionContext:
    """逐帧观察的上下文。"""

    pts_ms: int
    scene_index: int
    prev_description: str | None = None
    prompt_version: str = "v1"


class VisionObservation(BaseModel):
    """VLM 单帧输出，对应 ``docs/05`` §5.3 的 JSON。"""

    model_config = ConfigDict(extra="forbid")

    description: str
    subjects: list[str] = Field(default_factory=list)
    actions: list[str] = Field(default_factory=list)
    objects: list[str] = Field(default_factory=list)
    visible_text: list[str] = Field(default_factory=list)
    shot_type: str = "unknown"
    quality: FrameQuality = "clear"
    importance: float = Field(default=0.0, ge=0.0, le=1.0)


@runtime_checkable
class Provider(Protocol):
    """所有 provider 的公共属性。"""

    name: str
    task: Task
    capability: ProviderCapability


class AsrProvider(Provider, Protocol):
    """语音转写。"""

    async def transcribe(
        self,
        audio_path: Path,
        *,
        language: str,
        progress: Callable[[float], None] | None = None,
    ) -> list[AsrSegment]:
        """转写单个音频块，返回按时间升序的段落。"""
        ...


class OcrProvider(Provider, Protocol):
    """画面文字识别。"""

    async def recognize(
        self,
        image: bytes,
        *,
        mode: OcrMode,
        hints: dict[str, object] | None = None,
    ) -> list[OcrBlock]:
        """识别单张图片中的文本块。"""
        ...


class FaceProvider(Provider, Protocol):
    """人脸检测（不做身份识别）。"""

    async def detect(
        self,
        image: bytes,
        *,
        hints: dict[str, object] | None = None,
    ) -> list[FaceDetection]:
        """检测单张图片中的人脸。"""
        ...


class VlmProvider(Provider, Protocol):
    """逐帧画面理解。"""

    async def observe(self, image: bytes, *, context: VisionContext) -> VisionObservation:
        """观察单帧；schema 校验与修复重试由上层统一做。"""
        ...


class LlmProvider(Provider, Protocol):
    """结构化文本生成。"""

    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: type[ModelT],
        temperature: float = 0.2,
    ) -> ModelT:
        """按给定 schema 返回结构化输出。"""
        ...
