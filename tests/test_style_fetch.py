"""参考文章 URL 抓取与正文提取测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import BaseModel

from densify.core.config import Config
from densify.core.errors import DensifyError
from densify.pipeline.cache import StageCache
from densify.pipeline.runner import RunManager
from densify.providers.base import ProviderCapability
from densify.writer.style_fetch import (
    extract_markdown_from_html,
    fetch_style_url,
    is_url,
    resolve_style_source,
)


def test_is_url_checks_http_schemes() -> None:
    assert is_url("https://mp.weixin.qq.com/s/abc")
    assert is_url("http://example.com/article.md")
    assert not is_url("/tmp/article.md")
    assert not is_url(Path("style.md"))
    assert not is_url(None)


def test_extract_wechat_article_and_skip_noise() -> None:
    html_doc = """
    <html>
      <head>
        <title>忽略标题</title>
        <meta property="og:title" content="实测对比：功耗如何降 20%" />
        <style>.hidden { display: none; }</style>
      </head>
      <body>
        <nav>导航栏不应进入正文</nav>
        <h1 id="activity-name">实测对比：功耗如何降 20%</h1>
        <div id="js_content">
          <section><p>第一段说明实测环境与对比方法，数据完整可复现。</p></section>
          <h2>核心结论</h2>
          <blockquote>关键引语：短句推进，少讲套话。</blockquote>
          <ul><li>对比项 A：下降 20%</li><li>对比项 B：峰值 45 度</li></ul>
          <script>window.__hack = 1;</script>
        </div>
        <footer>版权归原作者所有</footer>
      </body>
    </html>
    """
    md = extract_markdown_from_html(html_doc)
    assert "# 实测对比：功耗如何降 20%" in md
    assert "第一段说明实测环境与对比方法" in md
    assert "## 核心结论" in md
    assert "> 关键引语：短句推进，少讲套话。" in md
    assert "- 对比项 A：下降 20%" in md
    assert "导航栏不应进入正文" not in md
    assert "window.__hack" not in md
    assert "版权归原作者所有" not in md


def test_extract_generic_article_and_blocked_captcha() -> None:
    generic = """
    <html><body>
      <header>网站头部导航</header>
      <article>
        <h1>通用博客文章标题</h1>
        <p>这是一篇结构清晰的科技评论文章，包含超过四十个字的真实观察与推理细节。</p>
      </article>
      <footer>页脚</footer>
    </body></html>
    """
    md = extract_markdown_from_html(generic)
    assert "# 通用博客文章标题" in md
    assert "这是一篇结构清晰的科技评论文章" in md
    assert "网站头部导航" not in md

    blocked = "<html><body>环境异常，请完成 wappoc_appmsgcaptcha 验证后访问</body></html>"
    with pytest.raises(DensifyError) as exc:
        extract_markdown_from_html(blocked)
    assert exc.value.code == "STYLE_FETCH_BLOCKED"


@pytest.mark.asyncio
async def test_fetch_style_url_and_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"count": 0}
    sample_html = (
        "<html><body><article><h1>在线风格样例</h1>"
        "<p>实测数据先行，每一段只讲一个具体结论，避免空洞形容词与套话。"
        "接着拆解实验环境、峰值温度与功耗变化，保留原始数字与真实对照。</p>"
        "</article></body></html>"
    )

    class _FakeClient:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, url: str) -> httpx.Response:
            calls["count"] += 1
            if url.endswith(".md"):
                return httpx.Response(
                    200,
                    text="# 纯 Markdown 样例\n\n短句拆解核心问题，配合具体数字给出判断结论，避免空洞修辞。\n",
                    headers={"content-type": "text/markdown; charset=utf-8"},
                    request=httpx.Request("GET", url),
                )
            return httpx.Response(
                200,
                text=sample_html,
                headers={"content-type": "text/html; charset=utf-8"},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)

    md_res = await fetch_style_url("https://example.test/style.md")
    assert md_res["title"] == "纯 Markdown 样例"
    assert calls["count"] == 1

    cache = StageCache(tmp_path / "cache")
    saved_path = tmp_path / "style_source.md"
    path1, text1 = await resolve_style_source(
        "https://example.test/post/1",
        save_to=saved_path,
        cache=cache,
    )
    assert path1 == saved_path and saved_path.is_file()
    assert "在线风格样例" in text1
    assert calls["count"] == 2

    # 第二次应命中 StageCache，不再发起 HTTP 请求。
    _, text2 = await resolve_style_source(
        "https://example.test/post/1",
        save_to=saved_path,
        cache=cache,
    )
    assert text2 == text1
    assert calls["count"] == 2


class _StyleOnlyLlm:
    name = "mock"
    task = "llm"
    capability = ProviderCapability(supports_json_mode=True)

    async def complete_json(
        self,
        *,
        system: str,
        user: str,
        schema: type[BaseModel],
        temperature: float = 0.2,
    ) -> BaseModel:
        del system, user, temperature
        return schema.model_validate({"name": "网页抓取风格", "excerpts": ["网页提取示例片段。"]})


@pytest.mark.asyncio
async def test_runner_resolves_style_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()

    async def _fake_fetch(url: str, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        return {
            "url": url,
            "title": "网页参考标题",
            "markdown": "# 网页参考标题\n\n短句先行，用真实数据说话，每一段只聚焦一个判断。\n",
            "chars": 28,
        }

    monkeypatch.setattr("densify.writer.style_fetch.fetch_style_url", _fake_fetch)
    monkeypatch.setattr(
        "densify.pipeline.runner.build",
        lambda task, name, cfg: _StyleOnlyLlm(),
    )

    cfg = Config.model_validate(
        {
            "providers": {"llm": {"d": {"type": "openai_chat", "base_url": "https://mock"}}},
            "selection": {"llm": "llm.d"},
        }
    )
    mgr = RunManager()
    mgr.index_path = tmp_path / "run_index.json"
    run = mgr.create(
        project_id="p1",
        project_root=ws,
        source_path=tmp_path / "v.mp4",
        style_path=None,
        style_url="https://mp.weixin.qq.com/s/demo",
        target_chars=1500,
        sampling="standard",
    )
    await mgr.execute(run, cfg, from_stage="style", until_stage="style")
    assert run.status == "succeeded"
    assert (run.run_dir / "style_source.md").is_file()
    assert run.style_profile["name"] == "网页抓取风格"
