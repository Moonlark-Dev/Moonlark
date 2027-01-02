"""Chat 的模型 Provider 选择

Chat 的主模型可以在 OpenAI 与 Gemini 两套 SDK 之间切换，Provider 分两层：

- 全局默认：保存在 ``ChatGlobalSetting`` 的 ``model_provider`` 键中，由超级用户通过
  ``/chat model <openai|gemini>`` 修改，所有没有单独设置的会话共用；
- 分会话设置：保存在 ``ChatSessionSetting`` 的 ``(session_id, model_provider)`` 中，
  由 ``/chat model <openai|gemini> <session_id>`` 设置，用
  ``/chat model default [session_id]`` 恢复成跟随全局默认。

:func:`get_model_provider` 带 ``session_id`` 时先读分会话设置、没有再回落到全局默认；
不带 ``session_id`` 时只读全局默认。这里只影响 Chat 主模型（``MessageProcessor`` /
``MessageQueue`` 的会话请求）；Ask AI、Decision 判定、笔记整理、Image Describe 等其它
调用仍使用各自插件配置的模型。

除主模型外，两套 Provider 的缓存策略也不同（见 ``core/message.py`` 与
``core/processor.py``）：OpenAI / OpenCode Go 路径由 cache heartbeat 维持上下文前缀
缓存（预期 TTL 60 分钟，每 20 分钟心跳一次，必要时合并记忆整理，连续无新消息后
停止）；Gemini 仍按 5 分钟空闲阈值做 block 选择（滑动窗口），System Prompt 同时声明
内嵌图片与「图片被拦截后替换为文字描述」两种图片格式。
"""

from typing import Literal, Optional

from nonebot_plugin_orm import get_session
from sqlalchemy import delete, select

from ..models import ChatGlobalSetting, ChatSessionSetting

ModelProvider = Literal["openai", "gemini"]

# 全局设置表与会话设置表中保存 Provider 的键名
PROVIDER_SETTING_KEY = "model_provider"
DEFAULT_PROVIDER: ModelProvider = "openai"
VALID_PROVIDERS: tuple[ModelProvider, ...] = ("openai", "gemini")
# Gemini 的前缀缓存约 5 分钟过期，超过该时长就触发 block 选择
# （ChatContext.run_sliding_window），把不再相关的历史 block 清掉。
GEMINI_SLIDING_WINDOW_IDLE_SECONDS = 300
# OpenAI / OpenCode Go（deepseek-v4.1-flash）的期望缓存 TTL 与 heartbeat 参数。
# 2026-12-30/31 在 AxonHub 实测：同一 X-Opencode-Session 的前缀在 45~68 分钟空闲后
# 仍有多次高命中，113 分钟以上均未命中；12~56 分钟偶发未命中（网关副本/驱逐波动）。
# 取 60 分钟作为预期 TTL，每 20 分钟发一次心跳，连续 3 次无新消息（含发送失败）后
# 停止；失败的心跳不刷新 TTL，但下一次尝试同样间隔一个周期，避免连接异常时高频重试。
# 记忆整理最多每 3 次 heartbeat 合并一次（不是每次 heartbeat 都要求整理）。
OPENAI_CACHE_TTL_SECONDS = 3600
OPENAI_HEARTBEAT_INTERVAL_SECONDS = 1200
OPENAI_HEARTBEAT_MAX_SILENT_COUNT = 3
OPENAI_HEARTBEAT_MEMORY_EVERY = 3


def normalize_provider(value: str) -> Optional[ModelProvider]:
    """把用户输入规范化成 Provider 名；非法值返回 None"""
    normalized = value.strip().lower()
    if normalized in VALID_PROVIDERS:
        return normalized  # type: ignore[return-value]
    return None


def is_default_provider(value: str) -> bool:
    """用户输入是否为恢复默认的保留值 ``default``（也接受写法 ``:default:``）"""
    return value.strip().strip(":").lower() == "default"


async def get_global_model_provider() -> ModelProvider:
    """读取全局默认 Provider，未设置或值非法时回落到 openai"""
    async with get_session() as session:
        setting = await session.get(ChatGlobalSetting, {"key": PROVIDER_SETTING_KEY})
    if setting is None:
        return DEFAULT_PROVIDER
    return normalize_provider(setting.value) or DEFAULT_PROVIDER


async def set_global_model_provider(provider: ModelProvider) -> None:
    """更新全局默认 Provider"""
    async with get_session() as session:
        setting = await session.get(ChatGlobalSetting, {"key": PROVIDER_SETTING_KEY})
        if setting is None:
            await session.merge(ChatGlobalSetting(key=PROVIDER_SETTING_KEY, value=provider))
        else:
            setting.value = provider
            await session.merge(setting)
        await session.commit()


async def reset_global_model_provider() -> None:
    """删除全局默认 Provider，让它回到 ``DEFAULT_PROVIDER``"""
    async with get_session() as session:
        await session.execute(delete(ChatGlobalSetting).where(ChatGlobalSetting.key == PROVIDER_SETTING_KEY))
        await session.commit()


async def get_session_model_provider(session_id: str) -> Optional[ModelProvider]:
    """读取单个会话单独设置的 Provider；没有设置或值非法时返回 None（跟随全局）"""
    if not session_id:
        return None
    async with get_session() as db_session:
        setting = await db_session.get(
            ChatSessionSetting,
            {"session_id": session_id, "key": PROVIDER_SETTING_KEY},
        )
    if setting is None:
        return None
    return normalize_provider(setting.value)


async def set_session_model_provider(session_id: str, provider: ModelProvider) -> None:
    """为单个会话设置 Provider"""
    async with get_session() as session:
        setting = await session.get(
            ChatSessionSetting,
            {"session_id": session_id, "key": PROVIDER_SETTING_KEY},
        )
        if setting is None:
            await session.merge(ChatSessionSetting(session_id=session_id, key=PROVIDER_SETTING_KEY, value=provider))
        else:
            setting.value = provider
            await session.merge(setting)
        await session.commit()


async def clear_session_model_provider(session_id: str) -> bool:
    """删除会话的 Provider 设置，让它重新跟随全局默认；返回是否真的删掉了记录"""
    async with get_session() as session:
        setting = await session.get(
            ChatSessionSetting,
            {"session_id": session_id, "key": PROVIDER_SETTING_KEY},
        )
        if setting is None:
            return False
        await session.delete(setting)
        await session.commit()
        return True


async def list_session_model_providers() -> dict[str, ModelProvider]:
    """列出所有单独设置的会话及其 Provider（按会话 ID 排序，忽略非法值）"""
    async with get_session() as session:
        rows = (
            await session.scalars(
                select(ChatSessionSetting).where(ChatSessionSetting.key == PROVIDER_SETTING_KEY),
            )
        ).all()
    providers: dict[str, ModelProvider] = {}
    for row in rows:
        provider = normalize_provider(row.value)
        if provider is not None:
            providers[row.session_id] = provider
    return dict(sorted(providers.items()))


async def get_model_provider(session_id: Optional[str] = None) -> ModelProvider:
    """读取 Provider：带 ``session_id`` 时优先用该会话的设置，否则用全局默认"""
    if session_id:
        provider = await get_session_model_provider(session_id)
        if provider is not None:
            return provider
    return await get_global_model_provider()


def should_run_sliding_window(provider: ModelProvider) -> bool:
    """当前 Provider 是否仍按空闲时长裁剪上下文

    OpenAI / DeepSeek 路径的上下文从 reset 起一直保留到下一次重置，正常情况下不再
    执行滑动窗口；只有 Gemini 的前缀缓存很快过期，仍按 ``run_sliding_window`` 清理
    旧 block。
    """
    return provider == "gemini"


def uses_cache_heartbeat(provider: ModelProvider) -> bool:
    """当前 Provider 是否使用按 TTL 触发的缓存 heartbeat 维持前缀缓存（仅 OpenAI 路径）"""
    return provider == "openai"


async def get_sliding_window_idle_seconds(session_id: Optional[str] = None) -> Optional[float]:
    """当前 Provider 对应的滑动窗口空闲阈值（秒）；OpenAI 不使用滑动窗口时返回 None"""
    provider = await get_model_provider(session_id)
    if provider == "gemini":
        return GEMINI_SLIDING_WINDOW_IDLE_SECONDS
    return None
