from datetime import datetime, timedelta
from nonebot_plugin_apscheduler import scheduler
from typing import Literal, cast
from nonebot import get_driver, logger
from nonebot.adapters import Bot
from nonebot_plugin_alconna import Target
from nonebot_plugin_larklang.__main__ import get_group_language
from .base import BaseSession
from .group import GroupSession
from .private import PrivateSession

groups: dict[str, BaseSession] = {}


def get_session_directly(session_id: str) -> BaseSession:
    """
    获取指定会话对象

    Args:
        session_id: 会话 ID

    Returns:
        BaseSession 对象

    Raises:
        KeyError: 当会话不存在时
    """
    return groups[session_id]


async def post_group_event(
    session_id: str,
    event_prompt: str,
    trigger_mode: Literal["none", "probability", "all"],
) -> bool:
    """
    向指定会话发送事件

    Args:
        session_id: 会话 ID（群组 session key 或用户 session key）
        event_prompt: 事件的描述文本
        trigger_mode: 触发模式
            - "none": 不触发回复
            - "probability": 使用概率计算判断是否触发回复
            - "all": 强制触发回复

    Returns:
        bool: 是否成功执行
    """
    try:
        session = get_session_directly(session_id)
        await session.post_event(event_prompt, trigger_mode)
        return True
    except KeyError:
        return False


async def _discard_session(session: BaseSession) -> None:
    """清理一个初始化失败的会话（停用处理器、取消后台任务、停掉上下文保存）"""
    session.processor.enabled = False
    if session.processor.loop_task is not None:
        session.processor.loop_task.cancel()
    try:
        await session.processor.openai_messages.context.stop()
    except Exception as e:  # pragma: no cover - 清理失败不应掩盖 setup 的原始异常
        logger.warning(f"清理会话 {session.session_id} 失败: {e}")


async def _setup_session(session_id: str, session: BaseSession) -> None:
    """登记并初始化会话；初始化失败时把它移出 groups

    ``setup()`` 失败（例如工具定义文件缺失）时若把半初始化的会话留在 ``groups``
    里，后续消息会在这个永远不会处理消息的会话上排队：chat monitor 一直显示
    「解析中」，数据库里也不会再出现新消息。这里直接丢掉它，让下一条消息重新
    走一次完整的创建流程，并把失败暴露在日志里。
    """
    groups[session_id] = session
    try:
        await session.setup()
    except Exception:
        # 并发创建时 groups 里可能已经是另一个会话，别把别人的删掉
        if groups.get(session_id) is session:
            groups.pop(session_id, None)
        await _discard_session(session)
        raise


async def get_private_session(session_key: str, target: Target, bot: Bot) -> PrivateSession:
    """获取或创建私聊会话。

    Args:
        session_key: 私聊 session key（应使用 get_group_id() 获取，它在私聊中返回带 platform 前缀的 user ID）
        target: 消息目标
        bot: Bot 实例
    """
    if session_key not in groups:
        await _setup_session(session_key, PrivateSession(session_key, bot, target))
    return cast("PrivateSession", groups[session_key])


async def get_group_session_forced(group_id: str, target: Target, bot: Bot) -> GroupSession:
    """强制获取群会话（如果存在则返回已存在的，否则创建新的）"""
    if group_id not in groups:
        return await create_group_session(group_id, target, bot)
    return cast("GroupSession", groups[group_id])


async def group_disable(group_id: str) -> None:
    if group_id in groups:
        group = groups.pop(group_id)
        group.processor.enabled = False


async def reset_session(session_id: str, *, forget_events: bool = False) -> bool:
    """
    重置指定会话，清除所有历史消息并销毁 Session

    Args:
        session_id: 会话 ID（群组 ID 或用户 ID）
        forget_events: 是否同时遗忘该会话已生成的事件摘要。``/chat reset`` 这类用户主动
            重置会打开它：新上下文的元数据不再注入重置前的「此前的事件」，否则模型仍会
            记得重置前的对话。每日 4 点自动重置保持 ``False``，以事件摘要维持跨天连续性。

    Returns:
        bool: 是否成功重置
    """
    if session_id not in groups:
        return False

    session = groups.pop(session_id)
    session.processor.enabled = False
    session.processor.pending_notes.clear()
    if session.processor.loop_task:
        session.processor.loop_task.cancel()
    if session.processor._processing_task:
        session.processor._processing_task.cancel()
    if session.processor.openai_messages.fetcher_task:
        session.processor.openai_messages.fetcher_task.cancel()
    pending_note_task = getattr(session.processor, "_pending_note_cycle_task_handle", None)
    if pending_note_task:
        pending_note_task.cancel()
    heartbeat_task = getattr(session.processor, "_heartbeat_task_handle", None)
    if heartbeat_task:
        heartbeat_task.cancel()

    if forget_events:
        # 必须在生成新上下文之前推进游标：_initialize_context 会用事件摘要生成元数据。
        # 游标写入失败时仍然继续重置，避免用户指令因为旁路状态写不进去而完全失效。
        from ..ego.event_collector import set_event_forget_before

        try:
            await set_event_forget_before(session_id)
        except Exception as e:
            logger.warning(f"会话 {session_id} 的事件遗忘游标写入失败: {e}")

    # 保存现有记录并换用新的 context index（旧上下文留在数据库中等待归档）
    await session.processor.openai_messages.reset_context()
    await session.processor.openai_messages.context.stop()

    logger.info(f"Session {session_id} has been reset.")
    return True


async def create_group_session(group_id: str, target: Target, bot: Bot) -> GroupSession:
    """创建群会话，并查询群语言设置"""
    if group_id not in groups:
        lang_name = await get_group_language(group_id)
        await _setup_session(group_id, GroupSession(group_id, bot, target, lang_name=lang_name))
    return cast("GroupSession", groups[group_id])


async def create_private_session(session_key: str, target: Target, bot: Bot) -> PrivateSession:
    """创建私聊会话。

    Args:
        session_key: 私聊 session key（应使用 get_group_id() 获取，它在私聊中返回带 platform 前缀的 user ID）
        target: 消息目标
        bot: Bot 实例
    """
    if session_key not in groups:
        await _setup_session(session_key, PrivateSession(session_key, bot, target))
    return cast("PrivateSession", groups[session_key])


@scheduler.scheduled_job("interval", seconds=15, id="chat_idle_tasks")
async def _check_idle_tasks() -> None:
    """定期检查两类空闲任务

    - Gemini：累计足够消息且空闲达到滑动窗口触发时间的 90% 时生成待定笔记并整理
      记忆（``maybe_start_pending_note_cycle``）；
    - OpenAI：在缓存即将过期前发送 heartbeat，必要时把记忆整理合并进去，连续多次
      无新消息后停止（``maybe_start_cache_heartbeat``）。

    每 15 秒检查一次，确保能落在 20 分钟的 heartbeat 间隔内。
    """
    for session in list(groups.values()):
        try:
            await session.processor.maybe_start_pending_note_cycle()
        except Exception as e:
            logger.warning(f"[PendingNotes] 检查会话 {session.session_id} 触发条件失败: {e}")
        try:
            await session.processor.maybe_start_cache_heartbeat()
        except Exception as e:
            logger.warning(f"[Heartbeat] 检查会话 {session.session_id} 触发条件失败: {e}")


@scheduler.scheduled_job("cron", minute="*", id="trigger_group")
async def _() -> None:
    # 清理过期的交互请求
    total_expired_count = 0
    for session in groups.values():
        expired_count = session.cleanup_expired_interactions()
        total_expired_count += expired_count
    logger.debug(f"Will clean up {total_expired_count} expired session.")
    expired_session_id = []
    for session_id, session in groups.items():
        logger.debug(f"Triggering timer from {session_id=}.")
        await session.process_timer()


async def review_and_reset_all_sessions(source: str = "DailyReset") -> tuple[int, int, int]:
    """对当前所有活动会话执行 Note 整理，然后重置它们的消息队列（内存 + 数据库）

    整理的步骤：
    1. 补齐各会话尚未生成事件的消息，保证事件列表是完整的；
    2. 对每个会话执行 Note 整理——用整个聊天记录匹配出所有笔记，连同当天的事件列表
       交给 Decisions API 判定是否应当删除，命中则删除（见 ``review_session_notes``）；
    3. 重置每个会话的消息队列。

    Args:
        source: 调用来源，仅用于日志前缀（每日任务 / 手动指令）

    Returns:
        (处理的会话数, 删除的笔记数, 重置成功的会话数)
    """
    from ...utils.note_manager import review_session_notes

    try:
        from ...core.ego.event_collector import event_collector

        await event_collector.flush_pending(min_pending=0)
    except Exception as e:
        logger.warning(f"[{source}] 补齐会话事件失败（不影响重置）: {e}")

    reviewed = 0
    deleted_total = 0
    reset = 0
    for session_id, session in list(groups.items()):
        reviewed += 1
        # 每天重置前先处理还没整理的待定笔记：生成待定笔记 → 记忆整理轮次。
        # 结果事件等上下文重置后再推送，让它落在新一天的上下文里。
        pending_result = None
        try:
            # 每晚定时重置前无条件尝试一次（force_generate）：即使累计消息数没到阈值，
            # 也要把当天剩下的消息生成待定笔记并整理；没有缓存消息时内部会直接跳过。
            pending_result = await session.processor.run_pending_note_cycle(push_result=False, force_generate=True)
        except Exception as e:
            logger.exception(f"[{source}] 会话 {session_id} 的待定笔记整理失败: {e}")
        try:
            deleted = await review_session_notes(session)
            deleted_total += deleted
            if deleted:
                logger.info(f"[{source}] 会话 {session_id} 的 Note 整理删除了 {deleted} 条笔记")
        except Exception as e:
            logger.exception(f"[{source}] 会话 {session_id} 的 Note 整理失败: {e}")

        try:
            await session.processor.openai_messages.reset_context()
            reset += 1
            logger.info(f"[{source}] 已重置会话上下文: {session_id}")
            if pending_result is not None:
                try:
                    await session.processor.post_pending_note_result(pending_result)
                except Exception as e:
                    logger.warning(f"[{source}] 推送会话 {session_id} 的记忆整理结果失败: {e}")
        except Exception as e:
            logger.exception(f"[{source}] 重置会话 {session_id} 失败: {e}")

    return reviewed, deleted_total, reset


@scheduler.scheduled_job("cron", hour=4, id="daily_reset_message_queues")
async def _reset_all_message_queues() -> None:
    """每天凌晨4点整理所有会话的 Note 并重置它们的消息队列（内存 + 数据库）"""
    await review_and_reset_all_sessions(source="DailyReset")


@scheduler.scheduled_job("cron", hour=7, id="daily_context_archive")
async def _archive_expired_contexts() -> None:
    """每天上午 7 点归档超过三天的上下文（从数据库删除并落到本地 json），同时清理过期的会话事件"""
    from ..context_archive import archive_expired_contexts

    result = await archive_expired_contexts()
    if result.archived or result.failed or result.deleted_events:
        logger.info(
            f"[ContextArchive] 已归档 {len(result.archived)} 个上下文，失败 {len(result.failed)} 个，"
            f"删除过期会话事件 {result.deleted_events} 条",
        )


@get_driver().on_shutdown
async def _() -> None:
    for session in groups.values():
        await session.processor.openai_messages.save_to_db()
        await session.processor.openai_messages.context.stop()
