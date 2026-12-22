"""Provider 指数退避重试工具。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import TypeVar

from densify.core.errors import ProviderCallError

T = TypeVar("T")


async def retry_call(
    fn: Callable[[], Awaitable[T]],
    *,
    attempts: int = 3,
    base_delay: float = 1.0,
) -> T:
    """对可重试的 ``ProviderCallError`` 执行指数退避重试。"""
    max_attempts = max(1, attempts)
    last_error: ProviderCallError | None = None
    for attempt in range(max_attempts):
        try:
            return await fn()
        except ProviderCallError as exc:
            last_error = exc
            if not exc.retryable or attempt >= max_attempts - 1:
                raise
            await asyncio.sleep(base_delay * (2**attempt))
    assert last_error is not None  # pragma: no cover - 循环至少执行一次
    raise last_error
