"""QQ 官方机器人单聊自动建议（``suggest_prompt``）支持

自动建议是 QQ 机器人 API 在 2026-12-18 上线的功能：单聊的文本 / Markdown 消息
以及流式消息的最后一个分片可以携带最多 3 条建议，每条最多 20 个汉字，用户点击
后直接作为一条用户消息发出。

接口文档：
https://bot.q.qq.com/wiki/develop/api-v2/autogen/api/v2_users_user_openid_messages.post.html
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, Iterable

from nonebot.drivers import Request

if TYPE_CHECKING:
    from nonebot.adapters.qq import Bot as QQBot

# 单条消息最多携带的自动建议条数
MAX_SUGGESTIONS = 3
# 单条自动建议的最大长度（QQ 限制为 20 个汉字）
MAX_SUGGESTION_LENGTH = 20


def build_suggest_prompt(suggestions: Iterable[str]) -> list[dict[str, str]]:
    """把备选回复清洗成 ``suggest_prompt`` 字段

    去空白、去重、截断到平台长度限制并限制条数；返回空列表表示不携带自动建议。
    """
    prompts: list[dict[str, str]] = []
    seen: set[str] = set()
    for suggestion in suggestions:
        text = re.sub(r"\s+", " ", str(suggestion)).strip()[:MAX_SUGGESTION_LENGTH]
        if not text or text in seen:
            continue
        prompts.append({"text": text})
        seen.add(text)
        if len(prompts) >= MAX_SUGGESTIONS:
            break
    return prompts


async def send_c2c_message(
    bot: QQBot,
    openid: str,
    content: str,
    *,
    suggest_prompt: list[dict[str, str]] | None = None,
    msg_id: str | None = None,
    msg_seq: int | None = None,
    message_reference: str | None = None,
) -> dict[str, Any]:
    """发送一条单聊文本消息（可携带自动建议）

    适配器（1.7.3）尚未封装 ``suggest_prompt``，这里复用它的通用请求方法以获得
    鉴权与 access_token 刷新。
    """
    payload: dict[str, Any] = {"msg_type": 0, "content": content}
    if msg_id:
        payload["msg_id"] = msg_id
    if msg_seq is not None:
        payload["msg_seq"] = msg_seq
    if message_reference:
        payload["message_reference"] = {"message_id": message_reference}
    if suggest_prompt:
        payload["suggest_prompt"] = suggest_prompt
    request = Request(
        "POST",
        bot.adapter.get_api_base().joinpath("v2", "users", openid, "messages"),
        json=payload,
        timeout=30,
    )
    data = await bot._request(request)  # ruff: ignore[private-member-access]
    return data if isinstance(data, dict) else {}
