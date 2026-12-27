"""主动私聊控制器

在困倦度低于阈值时，每小时检查一次，使用 LLM 寻找发送者和主题。
"""

from collections import deque
from datetime import datetime, timezone
import time
from typing import TYPE_CHECKING, Any, Optional

from nonebot import logger
from nonebot_plugin_openai.utils.chat import fetch_json
from nonebot_plugin_openai.utils.message import get_messages
from nonebot_plugin_orm import get_session
from pydantic import BaseModel
from sqlalchemy import select

if TYPE_CHECKING:
    from .moonlark_main import MoonlarkMain

from ...config import config
from ...models import PrivateChatConfig, PrivateChatSession, ProactiveChatRecord
from ...utils.proactive import (
    DEFAULT_PROACTIVE_TIER,
    get_cooldown_hours,
    normalize_tier,
)

PROACTIVE_CHECK_INTERVAL = 3600

# 连续未回复主动私聊达到该次数后不再发起
MAX_UNREPLIED_COUNT = 2
# 决策历史保留条数（供 chat-monitor 展示）
DECISION_HISTORY_LIMIT = 100
# 注入决策提示词的近期主动私聊发送记录条数
RECENT_SEND_HISTORY_LIMIT = 10
# bot 可用性检查结果的缓存时间（秒）：同一次检查流程内多次读取复用，避免反复调用平台接口
BOT_AVAILABILITY_CACHE_TTL = 60


async def get_available_bot_ids() -> Optional[set[str]]:
    """获取当前可用（已连接且状态正常）的 bot ID 集合

    Returns:
        可用 bot ID 集合；返回 None 表示无法判断（nonebot_plugin_bots 不可用），
        调用方应跳过 bot 可用性过滤。
    """
    try:
        from nonebot import get_bots
        from nonebot_plugin_bots import is_bot_online
    except ImportError as e:
        logger.warning(f"[ProactiveChat] 无法加载 bot 状态检查，跳过 bot 在线过滤: {e}")
        return None

    available: set[str] = set()
    for bot_id in get_bots():
        try:
            if await is_bot_online(bot_id):
                available.add(bot_id)
        except Exception as e:
            logger.warning(f"[ProactiveChat] 获取 bot {bot_id} 状态失败: {e}")
    return available


def get_user_active_cooldown_hours() -> float:
    """用户主动私聊后的静默时长（小时）

    返回 0 或负数表示不启用该限制。
    """
    return float(config.proactive_chat_user_active_cooldown_hours)


def is_user_recently_active(chat_session: PrivateChatSession, now: Optional[float] = None) -> bool:
    """判断用户是否在「私聊静默期」内

    用户在静默期内主动私聊过 Moonlark，此时不应再向其发起主动私聊，
    以免在用户刚刚主动找过 Moonlark 后立刻反向打扰。
    """
    cooldown_hours = get_user_active_cooldown_hours()
    if cooldown_hours <= 0:
        return False
    last_message_time = chat_session.last_message_time
    if not last_message_time:
        return False
    if now is None:
        now = datetime.now().timestamp()
    return now - last_message_time < cooldown_hours * 3600


class ProactiveDecision(BaseModel):
    skip: bool = True
    target_nickname: str = ""
    topic: str = ""


class ProactiveChatController:
    def __init__(self, moonlark_main: "MoonlarkMain") -> None:
        self.moonlark_main = moonlark_main
        self._last_check_time: Optional[datetime] = None
        # 可用 bot 缓存：(bot ID 集合, 获取时间)；集合为 None 表示无法判断
        self._bot_availability: Optional[tuple[Optional[set[str]], float]] = None
        # 每次检查的决策记录（供 chat-monitor 展示与调试）
        self.decision_history: deque[dict[str, Any]] = deque(maxlen=DECISION_HISTORY_LIMIT)

    def _record(self, **info: Any) -> None:
        """记录一次主动私聊检查的决策过程，供 chat-monitor 展示。"""
        self.decision_history.append(
            {"time": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"), **info},
        )

    async def _get_available_bot_ids(self) -> Optional[set[str]]:
        """获取可用 bot ID 集合（带短缓存，一次检查流程内复用）"""
        now = time.monotonic()
        if self._bot_availability is not None and now - self._bot_availability[1] < BOT_AVAILABILITY_CACHE_TTL:
            return self._bot_availability[0]
        available = await get_available_bot_ids()
        self._bot_availability = (available, now)
        return available

    async def check_and_send(self) -> None:
        now = datetime.now()
        if self._last_check_time and (now - self._last_check_time).total_seconds() < PROACTIVE_CHECK_INTERVAL:
            return
        self._last_check_time = now

        if self.moonlark_main.state["sleep_mode"]:
            self._record(stage="sleep_mode")
            return
        if self.moonlark_main.sleep_controller.tiredness >= 0.74:
            self._record(stage="tiredness", tiredness=round(self.moonlark_main.sleep_controller.tiredness, 3))
            return

        try:
            if config.proactive_chat_continue_enabled:
                try:
                    if await self._try_continue_chat():
                        # 继续聊占用了本时段的主动私聊名额，不再进行常规主动私聊
                        return
                except Exception as e:
                    logger.exception(f"[ProactiveChat] 继续聊检查失败: {e}")
            candidates, skipped = await self._get_candidates()
            if not candidates:
                self._record(stage="no_candidates", skipped=skipped)
                return

            candidate_names = [info["nickname"] for info in candidates.values()]
            decision = await self._llm_decide(candidates)
            if decision is None:
                self._record(
                    stage="decision",
                    error="LLM 决策失败",
                    candidates_count=len(candidates),
                    candidates=candidate_names,
                )
                return
            if decision.skip:
                self._record(
                    stage="decision",
                    skip=True,
                    candidates_count=len(candidates),
                    candidates=candidate_names,
                )
                return

            result = await self._send_proactive(decision, candidates)
            self._record(
                stage="send",
                skip=False,
                target_nickname=decision.target_nickname,
                topic=decision.topic,
                candidates_count=len(candidates),
                skipped=skipped,
                result=result,
            )
        except Exception as e:
            logger.exception(f"[ProactiveChat] 检查失败: {e}")
            self._record(stage="error", error=str(e))

    async def _try_continue_chat(self) -> bool:
        """尝试向最近聊得较多的好友发起一次「继续聊」主动私聊

        这类用户通常刚私聊过、处于用户静默期内，因此这里不应用静默期限制；其他主动
        私聊门槛（好感度、上次主动私聊冷却、连续未回复、bot 可用、私聊开关）仍然生效。
        是否发送由 Decisions API 判断，好感度越低判定越保守。

        Returns:
            是否已经成功发送了一次「继续聊」主动私聊（会占用本时段的主动私聊名额）
        """
        from nonebot_plugin_larkuser.utils.user import get_user

        from ...utils.group import get_private_chat_enabled
        from .proactive_continue import (
            CONTINUE_CHAT_WINDOW_HOURS,
            build_continue_topic,
            get_recent_private_conversation,
            has_enough_recent_chat,
            judge_continue_topic,
        )

        now = datetime.now().timestamp()
        window_start = now - CONTINUE_CHAT_WINDOW_HOURS * 3600
        available_bots = await self._get_available_bot_ids()
        async with get_session() as db_session:
            all_sessions = (await db_session.execute(select(PrivateChatSession))).scalars().all()

        candidates: list[dict[str, Any]] = []
        for session in all_sessions:
            if available_bots is not None and session.bot_id not in available_bots:
                continue
            # 最近一条消息早于统计窗口，不可能在窗口内聊过较多内容
            if not session.last_message_time or session.last_message_time < window_start:
                continue
            user = await get_user(session.user_id)
            fav_display = user.get_display_fav()
            cooldown_hours = get_cooldown_hours(fav_display)
            # 与常规主动私聊一致：好感度过低或未建立好感度时不允许主动私聊
            if fav_display <= 0 or cooldown_hours == float("inf"):
                continue
            # 处于上次主动私聊的分级冷却期内
            if (
                session.last_proactive_message_time is not None
                and now - session.last_proactive_message_time < cooldown_hours * 3600
            ):
                continue
            # 连续多次未回复主动私聊，不再发起
            if session.unreplied_count >= MAX_UNREPLIED_COUNT:
                continue
            conversation = await get_recent_private_conversation(session.session_key, now)
            if conversation is None or not has_enough_recent_chat(conversation):
                continue
            # 用户关闭了私聊 Chat 时不能再主动发起
            if not await get_private_chat_enabled(session.user_id):
                continue
            candidates.append(
                {
                    "user_id": session.user_id,
                    "nickname": user.get_nickname(),
                    "fav": fav_display,
                    "fav_level": await user.get_fav_level(),
                    "last_message_time": session.last_message_time,
                    "conversation": conversation,
                },
            )

        if not candidates:
            return False
        # 好感度高的优先；同好感度下最近聊过的优先
        candidates.sort(key=lambda item: (item["fav"], item["conversation"].last_message_time), reverse=True)
        self._record(
            stage="continue_candidates",
            candidates_count=len(candidates),
            candidates=[item["nickname"] for item in candidates],
        )
        lang_str = getattr(self.moonlark_main, "lang_str", "zh_hans")
        for candidate in candidates:
            nickname = candidate["nickname"]
            conversation = candidate["conversation"]
            try:
                worthwhile = await judge_continue_topic(
                    conversation,
                    nickname=nickname,
                    favorability=candidate["fav"],
                    favorability_level=candidate["fav_level"],
                    lang_str=lang_str,
                )
            except Exception as e:
                logger.warning(f"[ProactiveChat] 继续聊判定异常（{nickname}）: {e}")
                continue
            if not worthwhile:
                self._record(stage="continue_decision", nickname=nickname, continue_chat=False)
                continue
            topic = build_continue_topic(conversation)
            decision = ProactiveDecision(skip=False, target_nickname=nickname, topic=topic)
            result = await self._send_proactive(
                decision,
                {
                    candidate["user_id"]: {
                        "nickname": nickname,
                        "fav": candidate["fav"],
                        "last_message_time": candidate["last_message_time"],
                    },
                },
                ignore_user_active=True,
            )
            sent = result.startswith("已向 ")
            self._record(
                stage="continue_send",
                nickname=nickname,
                topic=topic,
                sent=sent,
                result=result,
            )
            if sent:
                return True
        return False

    async def _get_candidates(self) -> tuple[dict[str, dict], dict[str, int]]:
        """筛选本次可以发起主动私聊的候选人

        Returns:
            (候选人字典, 各筛除原因对应的人数统计)
        """
        from nonebot_plugin_larkuser.utils.user import get_user

        candidates: dict[str, dict] = {}
        skipped = {"favorability": 0, "cooldown": 0, "user_active": 0, "unreplied": 0}
        disabled_count = 0
        now = datetime.now().timestamp()
        available_bots = await self._get_available_bot_ids()
        unavailable_users: list[str] = []
        async with get_session() as db_session:
            all_sessions = (await db_session.execute(select(PrivateChatSession))).scalars().all()
            all_configs = (await db_session.execute(select(PrivateChatConfig))).scalars().all()
        # 用户未配置过时按默认档位处理；配置表的 proactive_tier 由 /chat proactive 修改
        tier_by_user = {
            config.user_id: normalize_tier(getattr(config, "proactive_tier", None))
            for config in all_configs
            if getattr(config, "user_id", None) is not None
        }

        for session in all_sessions:
            # 记录对应的 bot 当前不可用（未连接或状态异常）时无法发送主动私聊，不作为候选
            if available_bots is not None and session.bot_id not in available_bots:
                unavailable_users.append(session.user_id)
                continue
            user = await get_user(session.user_id)
            nickname = user.get_nickname()
            tier = tier_by_user.get(session.user_id, DEFAULT_PROACTIVE_TIER)
            if tier == "off":
                disabled_count += 1
                continue
            # 冷却规则按原始好感度（0~1）判定；展示给决策提示词的仍是放大后的展示值
            favorability = user.get_fav() if hasattr(user, "get_fav") else user.get_display_fav()
            display_fav = user.get_display_fav() if hasattr(user, "get_display_fav") else round(favorability * 1000)
            cooldown_hours = get_cooldown_hours(favorability, tier)
            # 好感度过低或未建立好感度，不允许主动私聊
            if favorability <= 0 or cooldown_hours == float("inf"):
                skipped["favorability"] += 1
                continue
            # 处于分级冷却期内，不参与候选
            if session.last_proactive_message_time is not None:
                elapsed = now - session.last_proactive_message_time
                if elapsed < cooldown_hours * 3600:
                    skipped["cooldown"] += 1
                    continue
            # 用户刚刚主动私聊过：静默期内不主动打扰
            if is_user_recently_active(session, now):
                skipped["user_active"] += 1
                continue
            # 连续多次未回复主动私聊，不再发起
            if session.unreplied_count >= MAX_UNREPLIED_COUNT:
                skipped["unreplied"] += 1
                continue
            candidates[session.user_id] = {
                "nickname": nickname,
                "fav": display_fav,
                "last_message_time": session.last_message_time,
            }
        if disabled_count:
            skipped["off"] = disabled_count
        if unavailable_users:
            # 记录因 bot 不可用而跳过的用户，供 chat-monitor 排查
            self._record(stage="bot_unavailable", users=unavailable_users)
        if candidates or any(skipped.values()):
            logger.debug(f"[ProactiveChat] 候选筛选结果: candidates={len(candidates)} skipped={skipped}")
        return candidates, skipped

    async def _get_recent_sends(self) -> str:
        """获取最近若干次主动私聊的发送记录（时间 + 对象 + 内容）"""
        stmt = (
            select(ProactiveChatRecord)
            .order_by(ProactiveChatRecord.sent_at.desc(), ProactiveChatRecord.id.desc())
            .limit(RECENT_SEND_HISTORY_LIMIT)
        )
        async with get_session() as db_session:
            records = (await db_session.scalars(stmt)).all()

        if not records:
            return "暂无主动私聊发送记录。"

        lines = []
        # 查询时按时间倒序取最近 N 条，展示时恢复为时间正序
        for record in reversed(records):
            target = record.nickname or record.user_id
            lines.append(f"- [{record.sent_at.strftime('%m-%d %H:%M')}] 给 {target}: {record.content}")
        return "\n".join(lines)

    async def _get_non_candidate_private_session_keys(self, candidates: dict[str, dict]) -> set[str]:
        """获取不在本次候选名单中的私聊会话 key

        主动私聊决策的「当天各会话的事件和话题」只应包含群聊与候选人的私聊：
        其他私聊会话与本次决策无关，不应把对方的内容递给模型。
        """
        async with get_session() as db_session:
            rows = (
                await db_session.execute(
                    select(PrivateChatSession.session_key, PrivateChatSession.user_id).where(
                        PrivateChatSession.user_id.notin_(list(candidates)),
                    ),
                )
            ).all()
        return {session_key for session_key, _ in rows}

    async def _llm_decide(self, candidates: dict[str, dict]) -> Optional[ProactiveDecision]:
        from .event_collector import event_collector

        friend_list = "\n".join(f"- {info['nickname']} (好感度: {info['fav']})" for info in candidates.values())
        plan_text = self.moonlark_main.planner.get_plan_text()
        # 决策前先保证所有会话都不存在尚未生成事件的消息
        await event_collector.flush_pending()
        # 只取上次决策之后新产生的事件，避免重复喂入已经决策过的旧事件
        cursor = event_collector.get_decision_cursor()
        excluded_sessions = await self._get_non_candidate_private_session_keys(candidates)
        events_text = await event_collector.get_events_summary_since(cursor, exclude_session_ids=excluded_sessions)
        recent_sends_text = await self._get_recent_sends()
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        # 先用不含备忘录的模板渲染一次决策上下文，作为笔记筛选的上下文；system 消息不参与筛选。
        # 不能把备忘录本身放进筛选上下文，否则每条笔记的正文/关键词都会自我匹配。
        context_messages = await get_messages(
            "proactive_chat",
            friends=friend_list,
            plan=plan_text,
            events=events_text,
            notes="",
            recent_sends=recent_sends_text,
            current_time=current_time,
        )
        context_text = "\n".join(
            str(message.get("content", "")) for message in context_messages if message.get("role") != "system"
        )
        candidate_nicknames = [info["nickname"] for info in candidates.values()]
        notes_text = await self.moonlark_main.get_relevant_notes(
            context_text=context_text,
            candidate_nicknames=candidate_nicknames,
        )
        messages = await get_messages(
            "proactive_chat",
            friends=friend_list,
            plan=plan_text,
            events=events_text,
            notes=notes_text,
            recent_sends=recent_sends_text,
            current_time=current_time,
        )
        try:
            decision = await fetch_json(
                messages,
                ProactiveDecision,
                identify="ProactiveChat - Decide",
                reasoning_effort="low",
            )
        except Exception as e:
            logger.warning(f"[ProactiveChat] LLM 决策失败: {e}")
            return None
        # 仅在真正完成一次决策后推进游标，事件不会因为决策失败而丢失
        event_collector.advance_decision_cursor()
        return decision

    async def _send_proactive(
        self,
        decision: ProactiveDecision,
        candidates: dict[str, dict],
        *,
        ignore_user_active: bool = False,
    ) -> str:
        """向决策选中的用户发送主动私聊

        只允许向本次筛选出的候选人发送，并在真正发送前重新确认 bot 是否可用、
        用户是否刚私聊过，避免 LLM 编造昵称或决策期间状态变化后仍然打扰对方。

        ``ignore_user_active`` 为 True 时不检查用户静默期：这供「继续聊」使用，
        它本来就是因为对方刚聊过较多内容才发起的。
        """
        from nonebot import get_bot

        from ..proactive_chat import send_proactive_private_message

        target_user_id = next(
            (user_id for user_id, info in candidates.items() if info["nickname"] == decision.target_nickname),
            None,
        )
        if target_user_id is None:
            logger.warning(f"[ProactiveChat] 决策目标 {decision.target_nickname!r} 不在候选人列表中，已忽略")
            return f"未找到用户: {decision.target_nickname}"

        available_bots = await self._get_available_bot_ids()
        async with get_session() as db_session:
            chat_session = (
                await db_session.execute(select(PrivateChatSession).where(PrivateChatSession.user_id == target_user_id))
            ).scalar_one_or_none()

        if chat_session is None:
            return f"未找到用户: {decision.target_nickname}"

        # 发送前再次校验：bot 可能已离线，用户也可能刚私聊过
        if available_bots is not None and chat_session.bot_id not in available_bots:
            logger.warning(
                f"[ProactiveChat] bot {chat_session.bot_id} 当前不可用，跳过用户 {chat_session.user_id} 的主动私聊",
            )
            return f"{decision.target_nickname} 没有可用的 bot 在线"
        if not ignore_user_active and is_user_recently_active(chat_session):
            logger.info(f"[ProactiveChat] 用户 {decision.target_nickname} 刚刚私聊过，跳过本次主动私聊")
            return f"用户 {decision.target_nickname} 刚刚私聊过，已跳过"

        try:
            bot = get_bot(chat_session.bot_id)
            await send_proactive_private_message(bot, chat_session.user_id, decision.topic)
            logger.info(f"[ProactiveChat] 已向 {decision.target_nickname} 发送主动私聊: {decision.topic}")
        except Exception as e:
            logger.error(f"[ProactiveChat] 发送失败: {e}")
            return f"发送失败: {e}"
        # 连续未回复计数 +1（用户任意回复私聊消息时由 update_reply_status 重置）
        try:
            async with get_session() as db_session:
                db_chat_session = (
                    await db_session.execute(
                        select(PrivateChatSession).where(PrivateChatSession.user_id == target_user_id),
                    )
                ).scalar_one_or_none()
                if db_chat_session is not None:
                    db_chat_session.unreplied_count += 1
                    await db_session.commit()
        except Exception as e:
            logger.warning(f"[ProactiveChat] 更新未回复计数失败: {e}")
        return f"已向 {decision.target_nickname} 发送主动私聊"

    async def update_reply_status(self, user_id: str) -> None:
        """用户向 bot 发送任意私聊消息时调用，重置连续未回复计数"""
        try:
            async with get_session() as db_session:
                chat_session = (
                    await db_session.execute(select(PrivateChatSession).where(PrivateChatSession.user_id == user_id))
                ).scalar_one_or_none()
                if chat_session is not None and chat_session.unreplied_count > 0:
                    chat_session.unreplied_count = 0
                    await db_session.commit()
        except Exception as e:
            logger.exception(f"[ProactiveChat] update_reply_status 失败: {e}")
