"""参考文章 URL 自动抓取与 Markdown 正文提取（支持公众号、常见网页与在线 Markdown）。"""

from __future__ import annotations

import html
import re
from collections import deque
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from densify.core.errors import DensifyError
from densify.core.io import atomic_write_text
from densify.pipeline.cache import StageCache

_SKIP_TAGS = frozenset(
    {"script", "style", "noscript", "svg", "nav", "header", "footer", "aside", "template"}
)
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
_BLOCK_TAGS = frozenset(
    {
        "article",
        "blockquote",
        "div",
        "dl",
        "dt",
        "dd",
        "figcaption",
        "figure",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "hr",
        "li",
        "main",
        "ol",
        "p",
        "pre",
        "section",
        "table",
        "tr",
        "ul",
    }
)
_HEADING_LEVELS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 4, "h6": 4}
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,text/markdown,text/plain;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def is_url(value: str | Path | None) -> bool:
    """判断输入是否为 http/https URL。"""
    if value is None:
        return False
    text = str(value).strip().lower()
    return text.startswith(("http://", "https://"))


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str] = field(default_factory=dict)
    children: list[_Node | str] = field(default_factory=list)


class _DomBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _Node("root")
        self._stack: list[_Node] = [self.root]
        self._skip_depth = 0
        self.og_title = ""
        self.title_text = ""
        self._in_title = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta":
            prop = attr_map.get("property", "").lower() or attr_map.get("name", "").lower()
            if prop == "og:title" and attr_map.get("content") and not self.og_title:
                self.og_title = attr_map["content"].strip()
            return
        if tag == "title":
            self._in_title = True
        if self._skip_depth > 0 or tag in _SKIP_TAGS:
            if tag not in _VOID_TAGS:
                self._skip_depth += 1
            return

        node = _Node(tag=tag, attrs=attr_map)
        self._stack[-1].children.append(node)
        if tag not in _VOID_TAGS:
            self._stack.append(node)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "title":
            self._in_title = False
        if self._skip_depth > 0:
            if tag not in _VOID_TAGS:
                self._skip_depth -= 1
            return
        if tag in _VOID_TAGS:
            return
        for idx in range(len(self._stack) - 1, 0, -1):
            if self._stack[idx].tag == tag:
                del self._stack[idx:]
                break

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self.title_text += data
        if self._skip_depth > 0 or not data:
            return
        self._stack[-1].children.append(data)


def _find_first(root: _Node, predicate: Any) -> _Node | None:
    queue: deque[_Node] = deque([root])
    while queue:
        node = queue.popleft()
        if predicate(node):
            return node
        for child in node.children:
            if isinstance(child, _Node):
                queue.append(child)
    return None


def _inline_text(node: _Node | str) -> str:
    if isinstance(node, str):
        return node
    if node.tag == "br":
        return "\n"
    parts = [_inline_text(child) for child in node.children]
    return "".join(parts)


def _has_block_children(node: _Node) -> bool:
    for child in node.children:
        if isinstance(child, _Node) and (child.tag in _BLOCK_TAGS or _has_block_children(child)):
            return True
    return False


def _clean_inline(text: str) -> str:
    lines = [re.sub(r"[ \t\r\f\v]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _render_markdown(node: _Node, out: list[str]) -> None:
    tag = node.tag
    if tag in _HEADING_LEVELS:
        text = _clean_inline(_inline_text(node)).replace("\n", " ")
        if text:
            out.append(f"{'#' * _HEADING_LEVELS[tag]} {text}")
        return
    if tag == "blockquote":
        text = _clean_inline(_inline_text(node))
        if text:
            quoted = "\n".join(f"> {line}" for line in text.splitlines())
            out.append(quoted)
        return
    if tag == "li":
        text = _clean_inline(_inline_text(node)).replace("\n", " ")
        if text:
            out.append(f"- {text}")
        return
    if tag == "pre":
        text = _inline_text(node).strip("\n")
        if text.strip():
            out.append(f"```\n{text}\n```")
        return
    if tag == "hr":
        out.append("---")
        return

    if tag in _BLOCK_TAGS and not _has_block_children(node):
        text = _clean_inline(_inline_text(node))
        if text:
            out.append(text)
        return

    inline_buf: list[str] = []

    def _flush_inline() -> None:
        if not inline_buf:
            return
        text = _clean_inline("".join(inline_buf))
        inline_buf.clear()
        if text:
            out.append(text)

    for child in node.children:
        if isinstance(child, str):
            inline_buf.append(child)
        elif child.tag in _BLOCK_TAGS or _has_block_children(child):
            _flush_inline()
            _render_markdown(child, out)
        else:
            inline_buf.append(_inline_text(child))
    _flush_inline()


def _extract_title(builder: _DomBuilder) -> str:
    activity = _find_first(builder.root, lambda n: n.attrs.get("id") == "activity-name")
    if activity is not None:
        text = _clean_inline(_inline_text(activity)).replace("\n", " ")
        if text:
            return text
    if builder.og_title:
        return html.unescape(builder.og_title).strip()
    h1 = _find_first(builder.root, lambda n: n.tag == "h1")
    if h1 is not None:
        text = _clean_inline(_inline_text(h1)).replace("\n", " ")
        if text:
            return text
    if builder.title_text.strip():
        return html.unescape(builder.title_text).strip()
    return ""


def extract_markdown_with_title(html_text: str) -> tuple[str, str]:
    """从 HTML 提取 ``(title, markdown_text)``。"""
    if "wappoc_appmsgcaptcha" in html_text or (
        "环境异常" in html_text and "js_content" not in html_text
    ):
        raise DensifyError(
            "目标网页触发访问验证，无法自动抓取",
            code="STYLE_FETCH_BLOCKED",
            hint="请在浏览器打开并复制正文保存为 .md/.txt 后再选择",
        )

    builder = _DomBuilder()
    builder.feed(html_text)
    builder.close()

    container = (
        _find_first(builder.root, lambda n: n.attrs.get("id") == "js_content")
        or _find_first(builder.root, lambda n: n.tag == "article")
        or _find_first(builder.root, lambda n: n.tag == "main")
        or _find_first(builder.root, lambda n: n.tag == "body")
        or builder.root
    )

    blocks: list[str] = []
    _render_markdown(container, blocks)
    title = _extract_title(builder)

    body = "\n\n".join(blocks)
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    if len(re.sub(r"\s+", "", body)) < 40:
        raise DensifyError(
            "未能从链接提取到有效正文",
            code="STYLE_FETCH_EMPTY",
            hint="目标页面可能需登录/纯前端渲染，建议复制正文保存为 .md/.txt 后选择",
        )

    markdown = (
        f"# {title}\n\n{body}\n"
        if title and not body.lstrip().startswith(f"# {title}")
        else f"{body}\n"
    )
    return title, markdown


def extract_markdown_from_html(html_text: str) -> str:
    """从 HTML 字符串提取干净的 Markdown 正文。"""
    _, markdown = extract_markdown_with_title(html_text)
    return markdown


def _extract_md_title(markdown: str) -> str:
    for line in markdown.splitlines():
        clean = line.strip()
        if clean.startswith("# "):
            return clean[2:].strip()
    return ""


async def fetch_style_url(
    url: str,
    *,
    timeout_s: float = 20.0,
    max_bytes: int = 5 * 1024 * 1024,
) -> dict[str, Any]:
    """抓取 URL 网页或在线 Markdown，返回提取结果。"""
    clean_url = url.strip()
    parsed = urlparse(clean_url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise DensifyError(
            f"无效的参考文章链接：{url}",
            code="STYLE_URL_INVALID",
            hint="请输入以 http:// 或 https:// 开头的网页链接",
        )

    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            max_redirects=5,
            timeout=timeout_s,
            headers=_BROWSER_HEADERS,
        ) as client:
            response = await client.get(clean_url)
    except httpx.HTTPError as exc:
        raise DensifyError(
            "抓取参考文章链接失败",
            code="STYLE_FETCH_ERROR",
            hint=str(exc)[:300],
        ) from exc

    if response.status_code != 200:
        raise DensifyError(
            f"参考文章链接返回 HTTP {response.status_code}",
            code="STYLE_FETCH_HTTP",
            hint=f"URL: {clean_url}",
        )

    raw_bytes = response.content
    if len(raw_bytes) > max_bytes:
        raise DensifyError(
            "参考文章页面体积过大（> 5MB）",
            code="STYLE_FETCH_TOO_LARGE",
        )

    content_type = response.headers.get("content-type", "").lower()
    text = response.text.lstrip("\ufeff")
    looks_like_html = "<html" in text[:400].lower() or "<body" in text[:800].lower() or "js_content" in text[:2000]

    if ("text/markdown" in content_type or "text/plain" in content_type) and not looks_like_html:
        markdown = text.strip() + "\n"
        if len(re.sub(r"\s+", "", markdown)) < 40:
            raise DensifyError(
                "未能从链接提取到有效正文",
                code="STYLE_FETCH_EMPTY",
                hint="链接内容过短（少于 40 字）",
            )
        title = _extract_md_title(markdown)
    else:
        title, markdown = extract_markdown_with_title(text)

    return {
        "url": str(response.url),
        "title": title,
        "markdown": markdown,
        "chars": len(re.sub(r"\s+", "", markdown)),
    }


async def resolve_style_source(
    style_source: str | Path | None,
    *,
    save_to: Path | None = None,
    cache: StageCache | None = None,
) -> tuple[Path | None, str]:
    """统一解析参考文章（本地文件或 URL），必要时抓取并原子落盘。"""
    if style_source is None or not str(style_source).strip():
        return None, ""

    raw = str(style_source).strip()
    if is_url(raw):
        cache_key = cache.make_key("style_url", raw) if cache is not None else ""
        cached = cache.get("style_url", cache_key) if (cache is not None and cache_key) else None
        if isinstance(cached, dict) and cached.get("markdown"):
            markdown = str(cached["markdown"])
        else:
            fetched = await fetch_style_url(raw)
            markdown = str(fetched["markdown"])
            if cache is not None and cache_key:
                cache.put("style_url", cache_key, fetched)
        if save_to is not None:
            atomic_write_text(save_to, markdown)
            return save_to, markdown
        return None, markdown

    path = Path(raw).expanduser()
    if not path.is_file():
        raise DensifyError(
            f"参考文章文件不存在：{path}",
            code="STYLE_INVALID",
        )
    text = path.read_text(encoding="utf-8", errors="replace")
    return path.resolve(), text
