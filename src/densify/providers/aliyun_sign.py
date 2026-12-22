"""阿里云 ACS3-HMAC-SHA256 签名（OpenAPI V3 / 视觉智能、NLS Token）。"""

from __future__ import annotations

import hashlib
import hmac
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from urllib.parse import quote, urlparse

SIGNATURE_ALGORITHM = "ACS3-HMAC-SHA256"


def canonical_query(query: str) -> str:
    """按 key 排序并 URL 编码 query。"""
    if not query:
        return ""
    pairs: list[tuple[str, str]] = []
    for item in query.split("&"):
        if not item:
            continue
        key, _, value = item.partition("=")
        pairs.append((quote(key, safe=""), quote(value, safe="")))
    pairs.sort()
    return "&".join(f"{key}={value}" for key, value in pairs)


def sign_headers(
    *,
    method: str,
    url: str,
    action: str,
    version: str,
    access_key_id: str,
    access_key_secret: str,
    body: bytes = b"",
    extra_headers: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """返回可直接随请求发送的签名头（不含 Host，httpx 会自动补）。"""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    path = parsed.path or "/"
    query = canonical_query(parsed.query)

    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    nonce = uuid.uuid4().hex
    content_sha256 = hashlib.sha256(body).hexdigest()

    signed: dict[str, str] = {
        "host": host,
        "x-acs-action": action,
        "x-acs-content-sha256": content_sha256,
        "x-acs-date": now,
        "x-acs-signature-nonce": nonce,
        "x-acs-version": version,
    }
    if extra_headers:
        signed.update({key.lower(): value for key, value in extra_headers.items()})

    signed_names = ";".join(sorted(signed))
    canonical_headers = "".join(f"{name}:{signed[name]}\n" for name in sorted(signed))
    canonical_request = "\n".join(
        [method.upper(), path, query, canonical_headers, signed_names, content_sha256]
    )
    string_to_sign = "\n".join(
        [SIGNATURE_ALGORITHM, hashlib.sha256(canonical_request.encode()).hexdigest()]
    )
    signature = hmac.new(
        access_key_secret.encode(), string_to_sign.encode(), hashlib.sha256
    ).hexdigest()

    headers = {key: value for key, value in signed.items() if key != "host"}
    headers["Authorization"] = (
        f"{SIGNATURE_ALGORITHM} Credential={access_key_id},"
        f"SignedHeaders={signed_names},Signature={signature}"
    )
    return headers
