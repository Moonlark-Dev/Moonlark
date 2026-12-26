import asyncio
from dataclasses import dataclass
import secrets
import time
from typing import Optional

DEFAULT_CODE_TTL_SECONDS = 300
_MAX_CODES = 10_000


@dataclass(frozen=True)
class _OneClickEntry:
    user_id: str
    expires_at: float


_lock = asyncio.Lock()
_codes: dict[str, _OneClickEntry] = {}


def _purge_expired(now: float) -> None:
    expired = [key for key, entry in _codes.items() if now >= entry.expires_at]
    for key in expired:
        del _codes[key]


async def create_one_click_code(user_id: str, ttl_seconds: int = DEFAULT_CODE_TTL_SECONDS) -> str:
    """为指定用户生成一次性网页登录验证码，超过容量上限时淘汰最早条目。"""
    now = time.monotonic()
    ttl = max(1, ttl_seconds)
    async with _lock:
        _purge_expired(now)
        if len(_codes) >= _MAX_CODES:
            oldest_key = next(iter(_codes))
            del _codes[oldest_key]
        code = secrets.token_urlsafe(24)
        _codes[code] = _OneClickEntry(user_id=user_id, expires_at=now + ttl)
        return code


async def consume_one_click_code(code: str) -> Optional[str]:
    """原子消费一次性验证码；有效且未过期时返回 user_id，否则返回 None。"""
    normalized = code.strip()
    if not normalized:
        return None
    async with _lock:
        entry = _codes.pop(normalized, None)
    if entry is None or time.monotonic() >= entry.expires_at:
        return None
    return entry.user_id
