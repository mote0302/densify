"""云 provider 与设置页配置的单元测试（不发起真实网络请求）。"""

from __future__ import annotations

import asyncio
import hashlib
import io
import json
import sys
import types
import wave
from pathlib import Path
from typing import Any

import httpx
import pytest
from PIL import Image
from pydantic import BaseModel

from densify.core.config import ProviderConfig, load_config
from densify.core.errors import ProviderCallError
from densify.desktop import config_io
from densify.providers.aliyun_sign import sign_headers
from densify.providers.asr.aliyun_nls import AliyunNlsProvider
from densify.providers.asr.openai_chat_asr import (
    OpenAIChatAsrProvider,
    _resolve_dashscope_multimodal_endpoint,
)
from densify.providers.base import VisionContext
from densify.providers.factory import known_types
from densify.providers.http_utils import resolve_openai_endpoint
from densify.providers.ocr.aliyun_ocr import AliyunOcrProvider
from densify.providers.openai_chat import OpenAICompatibleProvider, _extract_json
from densify.providers.secrets import mask_secret, normalize_bearer_token


def test_cloud_provider_types_registered() -> None:
    types_map = known_types()
    assert "openai_chat_asr" in types_map["asr"]
    assert "qwen_asr" in types_map["asr"]
    assert "xiaomi_audio" in types_map["asr"]
    assert "openai_audio" in types_map["asr"]
    assert "aliyun_nls" in types_map["asr"]
    assert "rapidocr" in types_map["ocr"]
    assert "aliyun_ocr" in types_map["ocr"]


def test_aliyun_signature_shape() -> None:
    body = b"image-bytes"
    headers = sign_headers(
        method="POST",
        url="https://ocr-api.cn-hangzhou.aliyuncs.com/?Action=RecognizeGeneral&Version=2021-07-07",
        action="RecognizeGeneral",
        version="2021-07-07",
        access_key_id="ak-test",
        access_key_secret="sk-test",
        body=body,
    )
    assert headers["Authorization"].startswith("ACS3-HMAC-SHA256 Credential=ak-test,")
    assert "host" in headers["Authorization"]
    assert headers["x-acs-action"] == "RecognizeGeneral"
    assert headers["x-acs-content-sha256"] == hashlib.sha256(body).hexdigest()


@pytest.mark.parametrize("asr_type", ["openai_chat_asr", "xiaomi_audio", "aliyun_nls"])
def test_settings_roundtrip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    qapp: Any,
    asr_type: str,
) -> None:
    del qapp
    from densify.desktop.settings_dialog import SettingsDialog

    monkeypatch.setattr(config_io, "HOME", tmp_path)
    monkeypatch.setattr(config_io, "CONFIG_PATH", tmp_path / "config.toml")
    monkeypatch.setattr(config_io, "SECRETS_DIR", tmp_path / "secrets")

    dialog = SettingsDialog()
    dialog.llm_base.setText("https://example.test/v1")
    dialog.llm_model.setText("qwen3.8-flash")
    dialog.llm_key.setText("llm-key")
    dialog.asr_type.setCurrentIndex(dialog.asr_type.findData(asr_type))
    if asr_type == "aliyun_nls":
        dialog.nls_app_key.setText("app-key")
        dialog.nls_ak.setText("ak")
        dialog.nls_sk.setText("sk")
    else:
        dialog.asr_base.setText("https://asr.test/v1")
        if asr_type == "openai_chat_asr":
            dialog._reuse_llm_key_for_asr()
            assert dialog.asr_key.text() == "llm-key"
        else:
            dialog.asr_key.setText("asr-key")
    dialog.ocr_type.setCurrentIndex(0)
    dialog._save()
    dialog.close()
    dialog.deleteLater()

    raw = config_io.read_raw()
    assert raw["providers"]["asr"]["default"]["type"] == asr_type
    assert raw["providers"]["llm"]["default"]["enable_thinking"] is False
    config = load_config(tmp_path, global_path=tmp_path / "config.toml", env={})
    assert config.selection.asr == "asr.default"
    assert config.selection.ocr == "ocr.default"
    assert config.selected("asr") is not None
    assert config.selected("ocr") is not None


@pytest.mark.asyncio
async def test_aliyun_nls_protocol_and_task_failed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    wav_path = tmp_path / "test.wav"
    with wave.open(str(wav_path), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(16000)
        dst.writeframes(b"\x00\x00" * 1600)

    sent_json: list[dict[str, Any]] = []
    fail_mode = {"fail": False}

    class _FakeSocket:
        def __init__(self) -> None:
            self._queue: asyncio.Queue[str] = asyncio.Queue()

        async def __aenter__(self) -> _FakeSocket:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def send(self, data: Any) -> None:
            if isinstance(data, str):
                msg = json.loads(data)
                sent_json.append(msg)
                name = msg["header"]["name"]
                if name == "StartTranscription":
                    if fail_mode["fail"]:
                        await self._queue.put(
                            json.dumps(
                                {"header": {"name": "TaskFailed", "status": 40000001, "status_text": "InvalidAppKey"}}
                            )
                        )
                    else:
                        await self._queue.put(json.dumps({"header": {"name": "TranscriptionStarted"}}))
                elif name == "StopTranscription":
                    await self._queue.put(
                        json.dumps(
                            {
                                "header": {"name": "SentenceEnd"},
                                "payload": {"begin_time": 100, "time": 900, "result": "测试语音识别"},
                            }
                        )
                    )
                    await self._queue.put(json.dumps({"header": {"name": "TranscriptionCompleted"}}))

        async def recv(self) -> str:
            return await self._queue.get()

    fake_ws_client = types.ModuleType("websockets.asyncio.client")
    fake_ws_client.connect = lambda *args, **kwargs: _FakeSocket()  # type: ignore[attr-defined]
    fake_ws_asyncio = types.ModuleType("websockets.asyncio")
    fake_ws_asyncio.client = fake_ws_client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "websockets.asyncio", fake_ws_asyncio)
    monkeypatch.setitem(sys.modules, "websockets.asyncio.client", fake_ws_client)

    secret_file = tmp_path / "sk"
    secret_file.write_text("sk-secret", encoding="utf-8")
    cfg = ProviderConfig.model_validate(
        {
            "type": "aliyun_nls",
            "app_key": "app-123",
            "access_key_id": "ak-123",
            "access_key_secret_ref": f"file:{secret_file}",
        }
    )
    provider = AliyunNlsProvider(name="nls", config=cfg)

    async def _fake_token() -> str:
        return "tok-123"

    monkeypatch.setattr(provider, "_get_token", _fake_token)

    segments = await provider.transcribe(wav_path)
    assert len(segments) == 1
    assert segments[0].text == "测试语音识别"
    assert segments[0].start_ms == 100 and segments[0].end_ms == 900

    start_msg, stop_msg = sent_json[0], sent_json[1]
    assert start_msg["header"]["namespace"] == "SpeechTranscriber"
    assert start_msg["header"]["name"] == "StartTranscription"
    assert start_msg["payload"]["format"] == "pcm"
    assert start_msg["payload"]["sample_rate"] == 16000
    assert stop_msg["header"]["namespace"] == "SpeechTranscriber"
    assert stop_msg["header"]["name"] == "StopTranscription"
    assert stop_msg["header"]["task_id"] == start_msg["header"]["task_id"]

    fail_mode["fail"] = True
    with pytest.raises(ProviderCallError, match="InvalidAppKey"):
        await provider.transcribe(wav_path)


@pytest.mark.asyncio
async def test_aliyun_ocr_headers_and_subtitle_remap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    img = Image.new("RGB", (200, 100), color=(255, 255, 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    img_bytes = buf.getvalue()

    captured_headers: list[dict[str, str]] = []

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], content: bytes) -> httpx.Response:
            del content
            captured_headers.append(dict(headers))
            payload = {
                "Data": json.dumps(
                    {
                        "width": 400,
                        "height": 64,
                        "prism_wordsInfo": [
                            {
                                "word": "字幕文本",
                                "pos": [{"x": 40, "y": 16}, {"x": 200, "y": 48}],
                            }
                        ],
                    }
                )
            }
            return httpx.Response(200, json=payload, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    secret_file = tmp_path / "ocr_sk"
    secret_file.write_text("sk", encoding="utf-8")
    cfg = ProviderConfig.model_validate(
        {"type": "aliyun_ocr", "access_key_id": "ak", "access_key_secret_ref": f"file:{secret_file}"}
    )
    provider = AliyunOcrProvider(name="ali", config=cfg)

    blocks = await provider.recognize(img_bytes, mode="subtitle")
    assert len(blocks) == 1
    assert blocks[0].kind == "subtitle"
    assert blocks[0].bbox[1] >= 0.68
    assert "Content-Type" not in captured_headers[0]
    assert captured_headers[0]["content-type"] == "application/octet-stream"


@pytest.mark.asyncio
async def test_openai_chat_missing_secret_and_repair(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    missing_cfg = ProviderConfig.model_validate(
        {
            "type": "openai_chat",
            "base_url": "https://example.test/v1",
            "api_key_ref": f"file:{tmp_path / 'not_exists'}",
        }
    )
    missing_provider = OpenAICompatibleProvider(name="default", config=missing_cfg, task="llm")
    assert missing_provider.api_key == ""

    class _DummySchema(BaseModel):
        value: int

    with pytest.raises(ProviderCallError, match="API key"):
        await missing_provider.complete_json(system="s", user="u", schema=_DummySchema)

    key_file = tmp_path / "key"
    key_file.write_text("sk-ok", encoding="utf-8")
    ok_cfg = ProviderConfig.model_validate(
        {"type": "openai_chat", "base_url": "https://example.test/v1", "api_key_ref": f"file:{key_file}"}
    )
    ok_provider = OpenAICompatibleProvider(name="default", config=ok_cfg, task="vlm")

    responses = iter(
        [
            "not valid json",
            '{"description":"画面展示测试方块","subjects":["方块"],"actions":[],"objects":[],"visible_text":[],"shot_type":"medium","quality":"clear","importance":0.8}',
            "bad json",
            '{"value": 42}',
        ]
    )

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            del kwargs
            content = next(responses)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": content}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    obs = await ok_provider.observe(b"\xff\xd8\xff", context=VisionContext(pts_ms=0, scene_index=0))
    assert obs.description == "画面展示测试方块"
    parsed = await ok_provider.complete_json(system="s", user="u", schema=_DummySchema)
    assert parsed.value == 42


@pytest.mark.asyncio
async def test_openai_chat_asr_protocol_and_chunking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wav_path = tmp_path / "long.wav"
    with wave.open(str(wav_path), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(16000)
        dst.writeframes(b"\x00\x00" * (16000 * 12))

    calls: list[dict[str, Any]] = []
    contents: list[Any] = [
        "第一段语音",
        [{"type": "text", "text": "第二段语音"}],
        "第三段语音",
    ]
    chunk_idx = {"i": 0}
    first_400_done = {"sent": False}

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
            calls.append({"url": url, "headers": headers, "json": json})
            if not first_400_done["sent"] and "asr_options" in json:
                first_400_done["sent"] = True
                return httpx.Response(
                    400,
                    text="Unknown parameter: asr_options",
                    request=httpx.Request("POST", url),
                )
            content = contents[chunk_idx["i"]]
            chunk_idx["i"] += 1
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": content}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    key_file = tmp_path / "asr_key"
    key_file.write_text("sk-qwen-asr", encoding="utf-8")
    cfg = ProviderConfig.model_validate(
        {
            "type": "openai_chat_asr",
            "base_url": "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1",
            "model": "qwen3-asr-flash",
            "api_key_ref": f"file:{key_file}",
            "chunk_seconds": 5,
        }
    )
    provider = OpenAIChatAsrProvider(name="qwen", config=cfg)
    assert provider.protocol == "openai_chat"
    segments = await provider.transcribe(wav_path, language="zh")

    assert len(segments) == 3
    assert [seg.text for seg in segments] == ["第一段语音", "第二段语音", "第三段语音"]
    assert segments[0].start_ms == 0
    assert segments[1].start_ms == 5000
    assert segments[2].start_ms == 10000
    assert calls[0]["url"] == "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1/chat/completions"
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-qwen-asr"
    assert calls[0]["json"]["asr_options"] == {"language": "zh", "enable_itn": True}
    input_audio = calls[0]["json"]["messages"][0]["content"][0]["input_audio"]
    assert input_audio["data"].startswith("data:audio/wav;base64,")
    assert "format" not in input_audio
    assert "asr_options" not in calls[1]["json"]


@pytest.mark.asyncio
async def test_qwen_audio_31_dashscope_multimodal_protocol(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_url = (
        "https://cn-beijing.maas.qianwenaiapi.com/api/v1/services/aigc/multimodal-generation/generation"
    )
    assert (
        _resolve_dashscope_multimodal_endpoint(
            "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1"
        )
        == expected_url
    )
    assert (
        _resolve_dashscope_multimodal_endpoint("https://cn-beijing.maas.qianwenaiapi.com/api/v1")
        == expected_url
    )
    assert _resolve_dashscope_multimodal_endpoint(expected_url) == expected_url

    wav_path = tmp_path / "probe.wav"
    with wave.open(str(wav_path), "wb") as dst:
        dst.setnchannels(1)
        dst.setsampwidth(2)
        dst.setframerate(16000)
        dst.writeframes(b"\x00\x00" * 16000)

    calls: list[dict[str, Any]] = []
    responses: Any = iter(
        [
            (200, {"output": {"text": "你好世界"}}),
            (200, {"output": {"text": ""}}),
            (200, {"output": {"choices": [{"message": {"content": [{"text": "分段内容"}]}}]}}),
            (
                400,
                {
                    "request_id": "req-no-words",
                    "code": "CLIENT_ERROR",
                    "message": "ASR_RESPONSE_HAVE_NO_WORDS",
                },
            ),
        ]
    )

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
            calls.append({"url": url, "headers": headers, "json": json})
            status_code, body = next(responses)
            return httpx.Response(
                status_code,
                json=body,
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    key_file = tmp_path / "qwen31_key"
    key_file.write_text("sk-qwen-31", encoding="utf-8")
    cfg = ProviderConfig.model_validate(
        {
            "type": "openai_chat_asr",
            "base_url": "https://cn-beijing.maas.qianwenaiapi.com/compatible-mode/v1",
            "model": "qwen-audio-3.1-asr-flash",
            "api_key_ref": f"file:{key_file}",
        }
    )
    provider = OpenAIChatAsrProvider(name="qwen31", config=cfg)
    assert provider.protocol == "dashscope_multimodal"
    assert provider.endpoint == expected_url

    segs1 = await provider.transcribe(wav_path, language="zh")
    assert [s.text for s in segs1] == ["你好世界"]
    assert calls[0]["url"] == expected_url
    assert calls[0]["headers"]["Authorization"] == "Bearer sk-qwen-31"
    assert calls[0]["headers"]["X-DashScope-SSE"] == "disable"
    assert calls[0]["json"]["model"] == "qwen-audio-3.1-asr-flash"
    assert calls[0]["json"]["parameters"] == {"format": "wav", "sample_rate": "16000"}
    assert calls[0]["json"]["input"]["messages"][0]["content"][0]["input_audio"]["data"].startswith(
        "data:audio/wav;base64,"
    )

    segs2 = await provider.transcribe(wav_path, language="zh")
    assert segs2 == []

    segs3 = await provider.transcribe(wav_path, language="zh")
    assert [s.text for s in segs3] == ["分段内容"]

    segs4 = await provider.transcribe(wav_path, language="zh")
    assert segs4 == []


def test_secret_normalization_and_masking() -> None:
    assert normalize_bearer_token("sk-abc123") == "sk-abc123"
    assert normalize_bearer_token("Bearer sk-abc123") == "sk-abc123"
    assert normalize_bearer_token("bearer  sk-abc123") == "sk-abc123"
    assert normalize_bearer_token('"sk-abc123"') == "sk-abc123"
    assert normalize_bearer_token("'Bearer sk-abc123'") == "sk-abc123"
    assert normalize_bearer_token('Bearer "sk-abc\r\n123"') == "sk-abc123"
    assert normalize_bearer_token("\ufeff\u200bBearer sk-abc\u200c123\u00a0") == "sk-abc123"

    assert mask_secret("") == "empty"
    assert mask_secret("12345678") == "len=8"
    assert "1234" not in mask_secret("12345678")
    masked = mask_secret("sk-secret-9999")
    assert masked == "len=14, tail=***9999"
    assert "sk-secret" not in masked


def test_resolve_openai_endpoint() -> None:
    assert (
        resolve_openai_endpoint("https://example.test/v1", "/chat/completions")
        == "https://example.test/v1/chat/completions"
    )
    assert (
        resolve_openai_endpoint("https://example.test/v1/", "chat/completions")
        == "https://example.test/v1/chat/completions"
    )
    assert (
        resolve_openai_endpoint("https://example.test/v1/chat/completions", "/chat/completions")
        == "https://example.test/v1/chat/completions"
    )
    assert (
        resolve_openai_endpoint("\ufeff https://example.test/v1/ \u200b", "/audio/transcriptions")
        == "https://example.test/v1/audio/transcriptions"
    )


@pytest.mark.asyncio
async def test_openai_chat_sanitizes_endpoint_auth_and_formats_401_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_value = "sk-very-secret-token-7890"
    key_file = tmp_path / "key"
    key_file.write_text(f'\ufeff"Bearer {secret_value}"\r\n', encoding="utf-8")

    captured: list[dict[str, Any]] = []

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
            captured.append({"url": url, "headers": headers, "json": json})
            if len(captured) == 1:
                return httpx.Response(
                    200,
                    json={"choices": [{"message": {"content": '{"value": 7}'}}]},
                    request=httpx.Request("POST", url),
                )
            return httpx.Response(
                401,
                text='{"error":{"message":"invalid api key"}}',
                headers={"www-authenticate": 'Bearer realm="api"'},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    class _DummySchema(BaseModel):
        value: int

    cfg = ProviderConfig.model_validate(
        {
            "type": "openai_chat",
            "base_url": "https://example.test/v1/chat/completions/",
            "model": "qwen3.8-flash",
            "api_key_ref": f"file:{key_file}",
        }
    )
    provider = OpenAICompatibleProvider(name="default", config=cfg, task="llm")
    assert provider.api_key == secret_value
    assert provider.endpoint == "https://example.test/v1/chat/completions"

    ok = await provider.complete_json(system="s", user="u", schema=_DummySchema)
    assert ok.value == 7
    assert captured[0]["url"] == "https://example.test/v1/chat/completions"
    assert captured[0]["headers"]["Authorization"] == f"Bearer {secret_value}"
    assert captured[0]["headers"]["Content-Type"] == "application/json"
    assert captured[0]["headers"]["Accept"] == "application/json"

    with pytest.raises(ProviderCallError) as exc_info:
        await provider.complete_json(system="s", user="u", schema=_DummySchema)

    err = exc_info.value
    assert "LLM HTTP 401" in err.message
    assert err.hint is not None
    assert "POST https://example.test/v1/chat/completions" in err.hint
    assert "model=qwen3.8-flash" in err.hint
    assert f"len={len(secret_value)}, tail=***7890" in err.hint
    assert "invalid api key" in err.hint
    assert secret_value not in str(err)


def test_settings_test_box_is_plain_text_and_selectable(qapp: Any) -> None:
    del qapp
    from PySide6.QtCore import Qt

    from densify.desktop.settings_dialog import SettingsDialog

    box, label = SettingsDialog._make_test_box("默认提示")
    assert label.textFormat() == Qt.TextFormat.PlainText
    assert bool(label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse)
    box.close()
    box.deleteLater()


@pytest.mark.asyncio
async def test_openai_chat_timeout_and_connect_error_hints(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key_file = tmp_path / "key"
    key_file.write_text("sk-ok", encoding="utf-8")

    async def _no_sleep(_: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", _no_sleep)

    errors: Any = iter(
        [
            httpx.ReadTimeout(""),
            httpx.ReadTimeout(""),
            httpx.ReadTimeout(""),
            httpx.ConnectError("connection refused"),
            httpx.ConnectError("connection refused"),
            httpx.ConnectError("connection refused"),
        ]
    )

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, **kwargs: Any) -> httpx.Response:
            del url, kwargs
            raise next(errors)

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    class _DummySchema(BaseModel):
        value: int

    cfg = ProviderConfig.model_validate(
        {
            "type": "openai_chat",
            "base_url": "https://example.test/v1",
            "model": "qwen3.8-flash",
            "api_key_ref": f"file:{key_file}",
            "timeout_s": 120,
        }
    )
    provider = OpenAICompatibleProvider(name="default", config=cfg, task="llm")

    with pytest.raises(ProviderCallError) as timeout_exc:
        await provider.complete_json(system="s", user="u", schema=_DummySchema)
    assert "请求超时" in timeout_exc.value.message
    assert timeout_exc.value.hint is not None
    assert "ReadTimeout" in timeout_exc.value.hint
    assert "POST https://example.test/v1/chat/completions" in timeout_exc.value.hint
    assert "timeout=120s" in timeout_exc.value.hint

    with pytest.raises(ProviderCallError) as conn_exc:
        await provider.complete_json(system="s", user="u", schema=_DummySchema)
    assert "ConnectError" in conn_exc.value.message
    assert conn_exc.value.hint is not None
    assert "connection refused" in conn_exc.value.hint


@pytest.mark.asyncio
async def test_openai_chat_thinking_mode_strip_and_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _extract_json('<think>{"draft": 1}</think>\n{"ok": true}') == '{"ok": true}'

    key_file = tmp_path / "key"
    key_file.write_text("sk-ok", encoding="utf-8")

    payloads: list[dict[str, Any]] = []
    mode = {"reject_thinking_once": False}

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
            del headers
            payloads.append(dict(json))
            if mode["reject_thinking_once"] and "enable_thinking" in json:
                mode["reject_thinking_once"] = False
                return httpx.Response(
                    400,
                    text="Unknown field: enable_thinking",
                    request=httpx.Request("POST", url),
                )
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"value": 9}'}}]},
                request=httpx.Request("POST", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    class _DummySchema(BaseModel):
        value: int

    # 1. qwen3.8-flash + enable_thinking=None -> 自动下发 enable_thinking=False
    cfg_qwen_auto = ProviderConfig.model_validate(
        {
            "type": "openai_chat",
            "base_url": "https://example.test/v1",
            "model": "qwen3.8-flash",
            "api_key_ref": f"file:{key_file}",
        }
    )
    p_qwen = OpenAICompatibleProvider(name="default", config=cfg_qwen_auto, task="llm")
    assert (await p_qwen.complete_json(system="s", user="u", schema=_DummySchema)).value == 9
    assert payloads[-1]["enable_thinking"] is False

    # 2. gpt-4o + enable_thinking=None -> 不附带 enable_thinking
    cfg_gpt = ProviderConfig.model_validate(
        {
            "type": "openai_chat",
            "base_url": "https://example.test/v1",
            "model": "gpt-4o",
            "api_key_ref": f"file:{key_file}",
        }
    )
    p_gpt = OpenAICompatibleProvider(name="default", config=cfg_gpt, task="llm")
    await p_gpt.complete_json(system="s", user="u", schema=_DummySchema)
    assert "enable_thinking" not in payloads[-1]

    # 3. qwen3.8-flash + enable_thinking=True -> 不注入 enable_thinking=False
    cfg_qwen_on = ProviderConfig.model_validate(
        {
            "type": "openai_chat",
            "base_url": "https://example.test/v1",
            "model": "qwen3.8-flash",
            "api_key_ref": f"file:{key_file}",
            "enable_thinking": True,
        }
    )
    p_qwen_on = OpenAICompatibleProvider(name="default", config=cfg_qwen_on, task="llm")
    await p_qwen_on.complete_json(system="s", user="u", schema=_DummySchema)
    assert "enable_thinking" not in payloads[-1]

    # 4. 网关 400 拒绝 enable_thinking 时自动无参重试并记住状态
    mode["reject_thinking_once"] = True
    p_fallback = OpenAICompatibleProvider(name="default", config=cfg_qwen_auto, task="llm")
    count_before = len(payloads)
    res = await p_fallback.complete_json(system="s", user="u", schema=_DummySchema)
    assert res.value == 9
    assert len(payloads) == count_before + 2
    assert payloads[count_before]["enable_thinking"] is False
    assert "enable_thinking" not in payloads[count_before + 1]
    assert p_fallback._thinking_param_supported is False

    # 再次调用时不再发送 enable_thinking
    await p_fallback.complete_json(system="s", user="u", schema=_DummySchema)
    assert "enable_thinking" not in payloads[-1]
