"""OpenAI token 使用量记录与按 identify 聚合。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from nonebot import logger
from nonebot_plugin_orm import get_session
from sqlalchemy import func, select

from ..models import TokenUsageRecord


@dataclass(frozen=True)
class TokenUsage:
    """单次 OpenAI 请求的 token 用量。"""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0


@dataclass(frozen=True)
class WindowUsage:
    """某个时间窗口内一个 identify 的汇总。"""

    requests: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def cache_hit_rate(self) -> float | None:
        """缓存命中率（百分比）；没有输入 token 时无从计算。"""
        if self.prompt_tokens <= 0:
            return None
        return self.cached_tokens / self.prompt_tokens * 100

    def add(self, other: "WindowUsage") -> "WindowUsage":
        return WindowUsage(
            requests=self.requests + other.requests,
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            cached_tokens=self.cached_tokens + other.cached_tokens,
        )


@dataclass(frozen=True)
class IdentifyUsage:
    identify: str
    last_24h: WindowUsage
    last_7d: WindowUsage


def _read_field(source: Any, name: str) -> Any:
    """兼容 pydantic 对象与 dict 两种 usage 表示。"""
    if source is None:
        return None
    if isinstance(source, dict):
        return source.get(name)
    return getattr(source, name, None)


def extract_token_usage(usage: Any) -> TokenUsage:
    """从 OpenAI SDK 的 usage（或兼容网关返回的 dict）中提取 token 数。

    缓存命中优先读 OpenAI 的 ``prompt_tokens_details.cached_tokens``，读不到时
    回退到 DeepSeek 的 ``prompt_cache_hit_tokens``。输入/输出也兼容部分网关的
    ``input_tokens`` / ``output_tokens``。
    """
    prompt_tokens = _read_field(usage, "prompt_tokens")
    if prompt_tokens is None:
        prompt_tokens = _read_field(usage, "input_tokens")
    completion_tokens = _read_field(usage, "completion_tokens")
    if completion_tokens is None:
        completion_tokens = _read_field(usage, "output_tokens")
    prompt_details = _read_field(usage, "prompt_tokens_details")
    cached_tokens = _read_field(prompt_details, "cached_tokens")
    if cached_tokens is None:
        cached_tokens = _read_field(usage, "prompt_cache_hit_tokens")
    return TokenUsage(
        prompt_tokens=int(prompt_tokens or 0),
        completion_tokens=int(completion_tokens or 0),
        cached_tokens=int(cached_tokens or 0),
    )


async def record_token_usage(
    identify: str,
    model: str | None,
    usage: Any,
    *,
    recorded_at: datetime | None = None,
) -> None:
    """记录一次已完成的 OpenAI 请求；记录失败只记日志，不影响模型调用本身。"""
    token_usage = extract_token_usage(usage)
    # 与库中无时区的 DateTime 口径一致
    timestamp = recorded_at or datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    try:
        async with get_session() as session:
            session.add(
                TokenUsageRecord(
                    identify=identify,
                    model=model or "",
                    prompt_tokens=token_usage.prompt_tokens,
                    completion_tokens=token_usage.completion_tokens,
                    cached_tokens=token_usage.cached_tokens,
                    created_at=timestamp,
                ),
            )
            await session.commit()
    except Exception as error:
        logger.warning(f"[OpenAI] 记录 {identify} 的 token 使用量失败：{error}")


async def _aggregate_window(since: datetime) -> dict[str, WindowUsage]:
    async with get_session() as session:
        result = await session.execute(
            select(
                TokenUsageRecord.identify,
                func.count(TokenUsageRecord.id),
                func.coalesce(func.sum(TokenUsageRecord.prompt_tokens), 0),
                func.coalesce(func.sum(TokenUsageRecord.completion_tokens), 0),
                func.coalesce(func.sum(TokenUsageRecord.cached_tokens), 0),
            )
            .where(TokenUsageRecord.created_at >= since)
            .group_by(TokenUsageRecord.identify),
        )
        rows = result.all()
    return {
        identify: WindowUsage(
            requests=int(requests),
            prompt_tokens=int(prompt_tokens),
            completion_tokens=int(completion_tokens),
            cached_tokens=int(cached_tokens),
        )
        for identify, requests, prompt_tokens, completion_tokens, cached_tokens in rows
    }


async def get_identify_usage(now: datetime | None = None) -> list[IdentifyUsage]:
    """返回近 24 小时与近 7 天各 identify 的用量，按近 7 天总 token 倒序。"""
    # 与库中无时区的 DateTime 口径一致
    reference = now or datetime.now()  # ruff: ignore[call-datetime-now-without-tzinfo]
    last_24h = await _aggregate_window(reference - timedelta(hours=24))
    last_7d = await _aggregate_window(reference - timedelta(days=7))
    usages = [
        IdentifyUsage(
            identify=identify,
            last_24h=last_24h.get(identify, WindowUsage()),
            last_7d=last_7d.get(identify, WindowUsage()),
        )
        for identify in set(last_24h) | set(last_7d)
    ]

    usages.sort(key=lambda item: (-item.last_7d.total_tokens, -item.last_7d.requests, item.identify.lower()))
    return usages
