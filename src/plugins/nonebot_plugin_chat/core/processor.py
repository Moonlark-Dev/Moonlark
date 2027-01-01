import asyncio
import html
import json
import random
import re
import time
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, Optional

from nonebot.adapters import Event
from nonebot.adapters.onebot.v11 import Bot as OB11Bot
from nonebot.adapters.qq import Bot as QQBot
from nonebot.exception import ActionFailed
from nonebot.log import logger
from nonebot.typing import T_State
from nonebot_plugin_alconna import Target, UniMessage
from nonebot_plugin_larkuser import get_user
from nonebot_plugin_larkutils.subaccount import get_main_account
from nonebot_plugin_openai import generate_message, get_message, get_message_text
from nonebot_plugin_openai.types import Message as OpenAIMessage
from nonebot_plugin_openai.utils.chat import fetch_message
from nonebot_plugin_openai.utils.sanitize import strip_nul
from nonebot_plugin_orm import get_session

from nonebot_plugin_chat.utils.group import LinkParser
from nonebot_plugin_chat.utils.group_admin import (
    get_adapter_group_id,
    is_group_admin_feature_enabled,
    mute_group_member,
    unmute_group_member,
)
from nonebot_plugin_chat.utils.group_announcement import get_announcement_meta_text
from nonebot_plugin_chat.utils.token_bucket import TokenBucket

from ..config import config
from ..models import ChatGroup, PreTriggerSignals, UserProfile
from ..types import CachedMessage
from ..utils.ai_agent import AskAISession
from ..utils.bot_sender import is_bot_sender
from ..utils.emoji import QQ_EMOJI_MAP
from ..utils.fav_judge import decide_favor_change, get_favor_judge_state, record_favor_change
from ..utils.image import query_image_content
from ..utils.image_format import try_build_image_part
from ..utils.memory_query_agent import MemoryQueryAgent
from ..utils.message import MessageParser, generate_message_string
from ..utils.note_manager import get_context_notes
from ..utils.provider import (
    OPENAI_CACHE_TTL_SECONDS,
    OPENAI_HEARTBEAT_INTERVAL_SECONDS,
    OPENAI_HEARTBEAT_MAX_SILENT_COUNT,
    OPENAI_HEARTBEAT_MEMORY_EVERY,
    get_model_provider,
    get_sliding_window_idle_seconds,
    uses_cache_heartbeat,
)
from ..utils.qq_suggest import build_suggest_prompt, send_c2c_message
from ..utils.simhash import build_message_fingerprint
from ..utils.status_manager import get_status_manager
from ..utils.sticker_manager import get_sticker_manager
from ..utils.timing_stats import timing_stats_manager
from ..utils.token_cost import calculate_token_cost
from ..utils.tool_manager import ToolManager
from ..utils.tools.meme import MemeTools
from ..utils.tools.sticker import StickerTools
from .context import serialize_cached_message
from .enhance import ReplyEnhancer
from .gal_mode import BufferedMessage, GalModeManager
from .message import MessageQueue
from .stream_mode import StreamModeManager

if TYPE_CHECKING:
    from nonebot_plugin_chat.core.session.base import BaseSession


def _is_private_session(session: Any) -> bool:
    """兼容单元测试中未实现 ``get_session_type`` 的轻量会话桩对象。"""
    get_session_type = getattr(session, "get_session_type", None)
    return bool(callable(get_session_type) and get_session_type() == "private")


class MessageProcessor:
    # 已发送消息的 Token 退还记录最多保留多少条：撤回是一次很快的操作，
    # 没必要为整天发过的消息一直留着记录。
    SENT_MESSAGE_REFUND_LIMIT = 200
    # 距上次分析待定笔记后累计多少条真人消息才考虑生成待定笔记
    PENDING_NOTE_MESSAGE_THRESHOLD = 20
    # 会话空闲达到 provider 滑动窗口触发时间的该比例时才生成（贴着前缀缓存过期前触发）
    PENDING_NOTE_IDLE_RATIO = 0.9

    def __init__(self, session: "BaseSession"):
        # Chat 主模型支持图像（多模态）：图片直接嵌入上下文，不再生成 VLM 描述。
        # 关闭时回退为「VLM 描述图片 + query_image 按需追问」的方案。
        self.ENABLE_EMBEDDED_IMAGE = True
        self.session = session
        self.openai_messages = MessageQueue(self)
        self.enabled = True
        self.tool_manager = ToolManager(self)
        self.ai_agent = AskAISession(self.session.lang_str, self.tool_manager)
        self.memory_query_agent = MemoryQueryAgent(self.session.lang_str, self.tool_manager)
        self.sticker_manager = get_sticker_manager()
        self.cold_until = datetime.now()
        self.blocked = False
        self._latest_reasioning_content_cache = ""
        self.sticker_tools = StickerTools(self.session)
        self.meme_tools = MemeTools(self.session)
        # 私聊备选回复：发送缓存与备选回复生成
        self.gal_mode = GalModeManager(self)
        # 私聊流式发送：主模型流式请求与 QQ 官方流式消息分片
        self.stream_mode = StreamModeManager(self)
        # 群聊回复增强：发送前按 Chat 提示词与最近对话重写一次消息
        self.enhancer = ReplyEnhancer(self)
        self.functions = []
        self.loop_task = None
        self._processing_task = None
        self._message_processing = False
        self._restored = False
        # 上下文恢复失败后的最小重试间隔（秒）：恢复要读取整个上下文，失败时不能每条消息都重试
        self.STARTUP_RETRY_INTERVAL_SECONDS = 60
        self._last_startup_failure: Optional[datetime] = None
        self.consecutive_message_count = 0
        # 戳一戳冷却：记录当前会话最近被戳的时间戳（monotonic 秒）
        self._recent_poke_timestamps: list[float] = []
        # Token bucket 相关属性
        self.token_bucket = TokenBucket(6, -2)
        # 被 @ / 重要事件触发的那一轮：首条不超过此长度的消息不计费，即使 Token 为负也放行
        self.IMPORTANT_FREE_REPLY_CHARS = 100
        self.important_turn_quota = False
        # 已发送消息实际消耗的 Token（消息 ID -> 退还量），供 delete_message 撤回时退还。
        # 记录的是「实际扣掉的量」而不是名义花费：Token 池有下限，从 -2 再发长消息
        # 实际并没有多扣 Token，按名义花费退还等于凭空造 Token。
        self.sent_message_refunds: dict[str, float] = {}
        # Unlimited tokens 相关属性
        self.unlimited_tokens_remaining = 0
        self.unlimited_tokens_active = False
        # Pending notes 相关属性
        self.pending_notes: dict[int, dict[str, Any]] = {}
        self._next_pending_note_id: int = 0
        self._pending_note_lock = asyncio.Lock()
        # 待定笔记的自动触发状态：累计消息数、串行执行的整理轮次与结果记录
        self.pending_note_message_count = 0
        self._pending_note_cycle_lock = asyncio.Lock()
        self._pending_note_cycle_scheduled = False
        self._pending_note_cycle_task_handle: Optional[asyncio.Task] = None
        self._memory_round_active = False
        self._memory_round_added_notes: list[dict[str, Any]] = []
        self._last_active_user_id: str = ""
        # OpenAI 缓存 heartbeat：调度状态、连续无新消息次数、消息计数基线、距上次
        # 记忆整理的 heartbeat 次数
        self._heartbeat_scheduled = False
        self._heartbeat_task_handle: Optional[asyncio.Task] = None
        self._heartbeat_silent_count = 0
        self._heartbeat_last_message_counter = 0
        self._heartbeat_since_memory = 0

    async def query_image(self, image_id: str, query_prompt: str) -> str:
        return await query_image_content(image_id, query_prompt, self.session.lang_str)

    async def setup(self) -> None:
        self.functions = await self.tool_manager.select_tools("group")
        await self.ai_agent.setup()
        await self.memory_query_agent.setup()
        self.ensure_startup()

    def ensure_startup(self) -> None:
        """确保上下文恢复任务已经启动

        ``_startup`` 是后台任务，没有人 await 它；一旦它在恢复上下文时失败，
        ``_restored`` 会一直保持 False，消息只会堆在队列里（chat monitor 一直
        显示解析中），所以这里在失败后重新拉起它。

        重试要有间隔：恢复会读取整个上下文（可能上千条消息、含图片），失败时
        每条消息都重试会把事件循环拖住。间隔内的重试由会话定时任务负责。
        """
        if self._restored:
            return
        if self.loop_task is not None and not self.loop_task.done():
            return
        if self._last_startup_failure is not None:
            elapsed = (datetime.now() - self._last_startup_failure).total_seconds()
            if elapsed < self.STARTUP_RETRY_INTERVAL_SECONDS:
                return
        self.loop_task = asyncio.create_task(self._startup())

    async def send_reaction(self, message_id: str, emoji_id: str, set: bool = True) -> Optional[str]:
        if isinstance(self.session.bot, OB11Bot) and self.session.is_napcat_bot():
            await self.session.bot.call_api("set_msg_emoji_like", message_id=message_id, emoji_id=emoji_id, set=set)
        else:
            return await self.session.text("message.reaction_failed")

    async def accept_interaction_request(self, id_: str) -> None:
        interaction = self.session.remove_pending_interaction(id_)
        if interaction is None:
            logger.warning(f"Interaction request not found: {id_}")
            return
        nickname = interaction["nickname"]
        message_id = interaction.get("message_id", "")
        if message_id and self.session.is_napcat_bot():
            await self.send_reaction(message_id, config.rua_reaction_config.pending, set=False)
            await self.send_reaction(message_id, config.rua_reaction_config.enjoy)
            logger.info(f"Accepted interaction request: {id_} from {nickname} (recation sent)")

    async def refuse_interaction_request(self, id_: str, type_: Literal["dodge", "bite"]) -> None:
        """
        拒绝交互请求

        Args:
            id_: 交互请求 ID
            type_: 拒绝类型，dodge（躲开）或 bite（躲开并咬一口）

        Returns:
            处理结果消息
        """
        interaction = self.session.remove_pending_interaction(id_)
        if interaction is None:
            logger.warning(f"Interaction request not found: {id_}")
            return

        action_name = interaction["action"]["name"]
        nickname = interaction["nickname"]
        message_id = interaction.get("message_id", "")

        # 如果支持 reaction，切换 reaction 状态
        if message_id and self.session.is_napcat_bot():
            # 移除 pending reaction
            await self.send_reaction(message_id, config.rua_reaction_config.pending, set=False)
            # 添加对应状态的 reaction
            if type_ == "dodge":
                await self.send_reaction(message_id, config.rua_reaction_config.dodge)
                logger.info(f"Interaction {id_} from {nickname} is refused by dodge (reaction sent)")
            else:  # bite
                await self.send_reaction(message_id, config.rua_reaction_config.bite)
                logger.info(f"Interaction {id_} from {nickname} is refused by bite (reaction sent)")
        else:
            # 根据拒绝类型生成不同的提示
            if type_ == "dodge":
                # 发送拒绝消息到会话
                refuse_msg = await self.session.text(f"rua.actions.{action_name}.refuse_msg")
                await self.send_message(refuse_msg)
                logger.info(f"Interaction {id_} from {nickname} is refused by dodge")
            else:  # bite
                # 躲开并咬一口
                refuse_msg = await self.session.text("rua.bite_msg", nickname)
                await self.send_message(refuse_msg)
                logger.info(f"Interaction {id_} from {nickname} is refused by bite")

    async def judge_user_behavior(
        self,
        nickname: str,
        score: int,
        reason: str,
        message: str = "",
        confidence: float = 0.0,
    ) -> tuple[str, bool]:
        """评价用户行为并调整好感度

        Args:
            nickname: 被评价用户的昵称
            score: -2 ~ 2 的档位（0 不会走到这里）
            reason: 判定给出的理由
            message: 触发这次评价的消息原文，用于重复消息门控与落库
            confidence: 判定对本次 favor_score 的置信度（0-1）

        Returns:
            (给上层的结果文本, 好感度是否真的发生了变动)
        """
        # 获取用户 ID
        users = await self.session.get_users()
        if not (user_id := users.get(nickname)):
            return await self.session.text("judge.user_not_found", nickname), False
        user = await get_user(user_id, writable=True)
        if user.get_register_time() is None:
            return await self.session.text("judge.user_not_registered", nickname), False
        # 限制分数范围
        score = max(-2, min(2, score))
        # 冷却时间、每日上限与重复消息门控都由 FavorJudgeRecord 推导
        # （不再读写 LarkUser 的 chat_fav_judge_cache）
        now = datetime.now()
        state = await get_favor_judge_state(user_id, build_message_fingerprint(message), now)
        decision = decide_favor_change(score, confidence, state, now)
        if decision.rejection == "cooldown":
            return await self.session.text("judge.cooldown", nickname), False
        if decision.rejection == "daily_limit":
            return await self.session.text("judge.daily_limit", nickname), False
        if decision.rejection == "low_confidence":
            # 同一条消息被反复拿来刷好感度：抬高置信度要求，本次不变动好感度
            return (
                await self.session.text(
                    "judge.low_confidence",
                    nickname,
                    decision.similar_count,
                    f"{decision.required_confidence:.0%}",
                ),
                False,
            )
        await record_favor_change(
            user_id=user_id,
            session_id=self.session.session_id,
            nickname=nickname,
            message=message,
            score=score,
            delta=decision.delta,
            confidence=confidence,
            reason=reason,
            now=now,
        )
        await user.add_fav(decision.delta)
        logger.info(
            f"AI judged user {user_id} ({nickname}): {score} ({reason}), delta={decision.delta}, "
            f"confidence={confidence:.2f}, similar_count={decision.similar_count}",
        )
        asyncio.create_task(self.send_judge_response(score, reason, user_id))
        return await self.session.text("judge.success", nickname, reason), True

    async def send_judge_response(self, score: int, reason: str, user_id: str) -> None:
        # 添加 reaction
        if not self.session.is_napcat_bot():
            return
        user_messages = [msg for msg in self.session.cached_messages if msg.get("user_id") == user_id]
        if user_messages:
            messages_text = "\n".join(
                f"ID: {msg.get('message_id')}, Time: {msg.get('send_time').strftime('%H:%M:%S')}, Content: {msg.get('content')}"
                for msg in user_messages[-10:]
            )
            if score > 0:
                reaction_id = config.judge_reaction_config.add
            else:
                reaction_id = config.judge_reaction_config.sub
            try:
                system_prompt = await self.session.text("judge.message_analysis_system", reason)
                target_message_id = await fetch_message(
                    [
                        generate_message(system_prompt, "system"),
                        generate_message(messages_text, "user"),
                    ],
                    reasoning_effort="low",
                    identify="Judge Analysis",
                )
                target_message_id = target_message_id.strip()
                if target_message_id != await self.session.text("judge.not_found"):
                    if any([msg.get("message_id") == target_message_id for msg in user_messages]):
                        await self.send_reaction(target_message_id, reaction_id)
                        logger.info(f"Judged reaction sent to message {target_message_id}")
            except Exception as e:
                logger.exception(e)

    async def _startup(self) -> None:
        try:
            await self.openai_messages.start()
        except Exception as e:
            # 这个任务没有人 await，异常若抛出去会被静默吞掉（self.loop_task 持有引用，
            # asyncio 也不会报 "Task exception was never retrieved"）。记录后保持
            # _restored=False，交给 ensure_startup 在间隔之后重试。
            self._last_startup_failure = datetime.now()
            logger.exception(f"会话 {self.session.session_id} 上下文恢复失败: {e}")
            return
        self._restored = True
        self._last_startup_failure = None
        if self.enabled and self.session.message_queue:
            self.notify_message_queued()

    def notify_message_queued(self) -> None:
        if not self._restored:
            # 上下文还在恢复中（或上次恢复失败）：失败时重新拉起启动任务
            self.ensure_startup()
            return
        if not self.enabled or self._message_processing:
            return
        self._message_processing = True
        self._processing_task = asyncio.create_task(self._process_until_idle())

    async def _process_until_idle(self) -> None:
        try:
            while self.enabled and self.session.message_queue:
                try:
                    await self.get_message()
                except Exception as e:
                    logger.exception(e)
        finally:
            self._message_processing = False
            # 退出循环与新消息入队之间存在竞态：入队方看到 _message_processing 为 True
            # 会直接返回，而这里刚刚判断队列为空。补一次检查，避免消息卡在队列里。
            if self.enabled and self.session.message_queue:
                self.notify_message_queued()

    async def poke(self, target_name: str) -> Optional[str]:
        target_id = (await self.session.get_users()).get(target_name)
        if target_id:
            await self.session.send_poke(target_id)
        else:
            return await self.session.text("poke.not_found")

    async def parse_message(
        self,
        message: UniMessage,
        event: Event,
        state: T_State,
    ) -> tuple[str, list[bytes], list[str]]:
        parser = MessageParser(
            message,
            event,
            self.session.bot,
            state,
            self.session.lang_str,
            not self.ENABLE_EMBEDDED_IMAGE,
        )
        msg_str = await parser.parse()
        return (await LinkParser(msg_str, self.session.lang_str).parse()), parser.images, parser.fake_rich_text

    async def should_ignore_mention(self, user_id: str) -> bool:
        async with get_session() as db_session:
            group_config = await db_session.get(ChatGroup, {"group_id": self.session.session_id})
            if group_config:
                ignore_mention_list = json.loads(group_config.ignore_mention_user or "[]")
                return user_id in ignore_mention_list
        return False

    async def get_message(self) -> None:
        if not self.session.message_queue:
            await asyncio.sleep(1)
            return
        trigger_mode: Literal["none", "probability", "all"] = "none"
        self.consecutive_message_count = 0

        item = self.session.message_queue.pop(0)

        if item[0] == "event":
            # 处理事件类型队列项
            event_prompt, trigger_mode = item[1]  # type: ignore
            additional_info = await self.generate_event_additional_info()
            content = await self.session.text(
                "prompt.event_template",
                datetime.now().strftime("%H:%M:%S"),
                event_prompt,
                additional_info,
            )
            # 下一条事件到来时同样检查 OpenAI 缓存是否已超过 TTL
            try:
                await self.maybe_reset_expired_context()
            except Exception as e:
                logger.warning(f"[Heartbeat] 检查 TTL 过期上下文失败: {e}")
            # 缓存事件消息以便前端展示，同时作为 user 消息进入上下文
            event_msg: CachedMessage = {
                "content": event_prompt,
                "nickname": "Moonlark",
                "send_time": datetime.now(),
                "user_id": "",
                "platform_user_id": "",
                "self": True,
                "message_id": "",
                "images": [],
                "to_me": False,
                "triggered_reply": False,
                "mq_text": content,
            }
            await self.openai_messages.append_user_message_with_data(
                content,
                serialize_cached_message(event_msg),
                sub_type="event",
                trigger_type=trigger_mode,
                timestamp=event_msg["send_time"],
            )
            await self.session.on_cache_posted()

        elif item[0] == "message":
            # 处理消息类型队列项
            message, event, state, user_id, nickname, dt, mentioned, message_id, platform_user_id = item[1]
            mentioned = mentioned and not await self.should_ignore_mention(user_id)

            text, images, fake_rich_text = await self.parse_message(message, event, state)
            logger.debug(f"{text=}")
            if not text:
                return
            if "@Moonlark" not in text and mentioned and self.session.get_session_type() == "group":
                text = f"@Moonlark {text}"

            # 机器人账号（目前只有 QQ 官方适配器能给出发送者的 bot 标记）的消息照常进入
            # 上下文并在 additional_info 中标注，但绝不触发回复：即使它 @ 了 Moonlark。
            sender_is_bot = is_bot_sender(event, self.session.bot)

            msg_dict: CachedMessage = {
                "content": text,
                "nickname": nickname,
                "send_time": dt,
                "user_id": user_id,
                "platform_user_id": platform_user_id,
                "self": False,
                "message_id": message_id,
                "images": images,
                "to_me": mentioned,
                "triggered_reply": False,
                "fake_rich_text": fake_rich_text,
                "is_bot": sender_is_bot,
            }
            trigger_mode = "none" if sender_is_bot else ("all" if mentioned else "probability")
            await self.process_messages(msg_dict, trigger_mode)
            await self.session.on_cache_posted()
        logger.debug(f"{trigger_mode=} {self.blocked=}")
        self.token_bucket.add(
            {
                ("event", "probability"): 0.5,
                ("event", "all"): 1,
                ("event", "none"): 0.2,
                ("message", "probability"): 0.5,
                ("message", "all"): 1,
                ("message", "none"): 0.0,
            }[item[0], trigger_mode],
        )
        if (
            trigger_mode == "all" or (trigger_mode == "probability" and not self.session.message_queue)
        ) and not self.blocked:
            asyncio.create_task(self.generate_reply(trigger_mode == "all", item[0] == "event"))

    async def handle_timer(self, description: str) -> None:
        await self.session.add_event(await self.session.text("prompt.timer_triggered", description), "all")

    async def leave_for_a_while(self) -> None:
        await self.session.mute()

    async def generate_reply(self, important: bool = False, is_event: bool = False) -> None:
        # 被其他插件（如海龟汤）临时屏蔽时直接放弃回复：消息照常入上下文，
        # 但普通消息、事件、定时器、冷群接话与主动私聊都不会开口。
        from ..utils.suppression import is_chat_suspended

        if is_chat_suspended(self.session.session_id):
            logger.debug(f"会话 {self.session.session_id} 处于屏蔽状态，跳过本次回复")
            return
        if not important:
            await asyncio.sleep(5)
            # 等待期间可能刚好被屏蔽（游戏开局），醒来后再确认一次
            if is_chat_suspended(self.session.session_id):
                logger.debug(f"会话 {self.session.session_id} 处于屏蔽状态，跳过本次回复")
                return
        # 延迟导入以避免循环导入
        from .ego import moonlark_main

        dt = datetime.now()
        recent_message_count = len(
            [
                msg
                for msg in self.session.cached_messages
                if msg["send_time"] > dt - timedelta(minutes=1) and msg["self"]
            ],
        )

        # 如果在冷却期或消息为空，直接返回
        token_check_passed = self.token_bucket.get() > 0 or self.unlimited_tokens_active
        if not await self._check_rules(important, token_check_passed, recent_message_count):
            return
        self.cold_until = datetime.now() + timedelta(seconds=3)

        # 检查是否应该触发回复
        base_probability = 0.0
        if not important:
            base_probability = await self.session.get_probability()
            logger.debug(
                f"Accumulated length: {self.session.accumulated_text_length}, Trigger probability: {base_probability:.2%}",
            )
            probability = base_probability * min(1, 3 / (recent_message_count or 1))
            if random.random() > probability:
                return

        # 非 to_me 事件需要进行前触发信号分析
        if not important and random.random() > base_probability * 2:
            signals = await self.analyze_pre_trigger_signals()
            if signals is not None:
                gate_probability = self.calculate_gate_probability(signals)
                logger.debug(f"Pre-trigger gate probability: {gate_probability:.2%}")
                if random.random() > gate_probability:
                    logger.debug("Pre-trigger gate denied, skipping response")
                    return

        if self.session.get_session_type() == "group":
            self.openai_messages.continuous_response = self.openai_messages.continuous_response or important

        # 处理睡眠唤醒
        if moonlark_main.state["sleep_mode"]:
            if not important:
                return

            if is_event:
                # 重要事件：强制唤醒，使用事件文本作为原因
                message_contents = self.get_message_content_list()
                event_reason = message_contents[-1] if message_contents else "重要事件"
                await moonlark_main.sleep_controller.wake_up(event_reason, exclude_session_id=self.session.session_id)
                logger.info(f"[Processor] 重要事件强制唤醒: {event_reason[:100]}")
            else:
                # 被提及：通过 LLM 决策是否唤醒
                recent_text = await self.session.get_cached_messages_string(length=5)
                recent_msgs = recent_text.splitlines() if recent_text else []
                session_name = await self.session.get_session_name()
                last_msg = self.session.cached_messages[-1] if self.session.cached_messages else {}
                nickname = last_msg.get("nickname", "") if isinstance(last_msg, dict) else ""
                should_wake = await moonlark_main.handle_mention(
                    recent_msgs,
                    session_name=session_name,
                    nickname=nickname,
                    session_id=self.session.session_id,
                )
                if not should_wake:
                    return

        logger.info(f"Generating reply ({important=})...")
        # 标记触发回复的用户消息
        for cached_msg in reversed(self.session.cached_messages):
            if not cached_msg.get("self", False):
                cached_msg["triggered_reply"] = True
                break
        self.session.accumulated_text_length = 0
        # @ 插话（important）等待正在进行的请求结束后补发，而不是被 fetcher_lock 静默丢弃
        await self.openai_messages.fetch_reply(wait_if_busy=important, important=important)

    async def _check_rules(self, important: bool, token_check_passed: bool, recent_message_count: int) -> bool:
        checks = [
            # 冷却期只拦概率触发的回复：@ 插话是用户明确的召唤，不因 3 秒冷却被吞掉
            ("cold_until", self.cold_until > datetime.now() and not important, "冷却期"),
            ("messages_empty", len(self.openai_messages.messages) <= 0, "消息为空"),
            ("last_message_not_user", not self.openai_messages.is_last_message_from_user(), "最后一条消息不是用户"),
            ("min_messages", len(self.openai_messages.messages) < 5 and not important, "消息数量不足 5 条"),
            (
                "group_user_messages",
                not important
                and self.session.get_session_type() == "group"
                and self.session.count_user_messages() < self.session.GROUP_PROBABILITY_MIN_USER_MESSAGES,
                "群聊用户消息不足 5 条",
            ),
            ("excessive_self_reply", recent_message_count > 12 and not important, "近期自回复过多"),
            ("token_insufficient", not token_check_passed and not important, "Token 不足"),
        ]
        for name, result, desc in checks:
            logger.debug(f"规则检查 [{name}]: {desc} -> {'阻塞' if result else '通过'}")
        if any(result for _, result, _ in checks):
            logger.info("规则检查不通过，跳过 ...")
            return False
        return True

    async def append_tool_call_history(
        self,
        call_id: str,
        name: str,
        param: dict[str, Any],
        result: str | None = None,
    ) -> None:
        self.session.tool_calls_history.append(
            {
                "call_id": call_id,
                "name": name,
                "params": param,
                "result": result,
                "time": datetime.now().isoformat(),
            },
        )
        self.session.tool_calls_history = self.session.tool_calls_history[-5:]

    async def send_function_call_feedback(
        self,
        call_id: str,
        name: str,
        param: dict[str, Any],
    ) -> tuple[str, str, dict[str, Any]]:
        await self.append_tool_call_history(call_id, name, param)
        await self._record_daily_tool_call(name)
        return call_id, name, param

    async def _resolve_stat_user_id(self) -> str:
        last_uid = getattr(self, "_last_active_user_id", "")
        if last_uid:
            return last_uid
        session = getattr(self, "session", None)
        if _is_private_session(session):
            adapter_uid = getattr(session, "adapter_user_id", "")
            if adapter_uid:
                try:
                    from nonebot_plugin_larkutils.subaccount import get_main_account

                    return await get_main_account(str(adapter_uid))
                except Exception:
                    return str(adapter_uid)
        return ""

    async def _record_daily_tool_call(self, tool_name: str) -> None:
        from ..utils.daily_stats import record_chat_tool_call

        stat_uid = await self._resolve_stat_user_id()
        if stat_uid:
            await record_chat_tool_call(
                stat_uid,
                tool_name,
                is_private=_is_private_session(getattr(self, "session", None)),
            )

    async def send_function_call_result(self, result: Any) -> Any:
        if self.session.tool_calls_history:
            self.session.tool_calls_history[-1]["result"] = (
                result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
            )
        return result

    def _resolve_message_token_cost(self, message_content: str) -> int | None:
        """返回本条消息应扣的 Token；返回 ``None`` 表示额度不足、禁止发送。

        被 @ / 重要事件触发的轮次，首条消息即使 Token 为负数也放行；其中 100 字以内
        不计费，超出部分照常计费。闲聊轮次完全沿用原规则。
        """
        free_quota = self.important_turn_quota
        if free_quota:
            # 每个 important 轮次只有首条消息享受这个额度
            self.important_turn_quota = False
        if self.token_bucket.get() < 0 and not free_quota:
            return None
        if free_quota and len(message_content) <= self.IMPORTANT_FREE_REPLY_CHARS:
            return 0
        return calculate_token_cost(message_content)

    async def send_message(self, message_content: str, reply_message_id: str | None = None) -> str:
        # 仅在群聊中启用 token bucket 功能
        if self.session.get_session_type() == "group":
            if self.unlimited_tokens_active and self.unlimited_tokens_remaining > 0:
                self.unlimited_tokens_remaining -= 1
                token_cost = 0
                logger.info(f"Unlimited tokens: {self.unlimited_tokens_remaining} messages remaining")
                if self.unlimited_tokens_remaining <= 0:
                    self.unlimited_tokens_active = False
                    self.token_bucket.token = self.token_bucket.min_token
                    logger.info("Unlimited tokens exhausted, token pool reset to minimum")
            else:
                token_cost = self._resolve_message_token_cost(message_content)
                if token_cost is None:
                    return await self.session.text("message.token_insufficient", self.token_bucket.get())
        else:
            token_cost = 0
        # 群聊回复增强：发送前由模型按 Chat 提示词与最近对话重写一次（仅 openai provider 生效）
        enhancer = getattr(self, "enhancer", None)
        enhanced = False
        if enhancer is not None:
            message_content, enhanced = await enhancer.process(message_content)
        # 私聊流式发送：正文已经在模型流式输出时同步发给用户，这里只补记上下文
        stream_mode = getattr(self, "stream_mode", None)
        streamed_message_id = (
            await stream_mode.consume_streamed_message(message_content) if stream_mode is not None else None
        )
        if streamed_message_id is not None:
            self.session.last_activate = datetime.now()
            self.consecutive_message_count += 1
            await self._record_sent_message(message_content, streamed_message_id)
            # 流式消息在分片发送阶段就发出去了，没有走 _deliver_message 的计费，
            # 撤回时没有 Token 可退（退还量为 0），但仍然允许撤回。
            self._remember_sent_message(streamed_message_id, 0.0)
            self._record_reply_timing(reply_message_id)
            # 流式发送不经过发送缓存，这里把正文记给 gal-mode 用于生成本轮备选回复
            self.gal_mode.record_streamed_message(message_content)
            return await self.session.text(
                "message.sent_streamed",
                streamed_message_id,
                len(message_content),
                self.consecutive_message_count,
            )
        if stream_mode is not None and getattr(stream_mode, "streaming", False):
            # 本轮正文真的会以流式消息发出（见 StreamModeManager.streaming）：流式消息
            # 本身就是对触发消息的被动回复，这里如果还按 reply_message_id 再发一条引用
            # 回复，同一条内容会以「流式消息 + 引用回复」两条消息出现，所以直接把引用吞掉。
            reply_message_id = None
        if self.gal_mode.should_buffer():
            # 开启备选回复后，消息先进入发送缓存：当前消息留下，把上一条挤出去的消息发出。
            # 缓存里最后一条会在本轮结束时连同备选回复（QQ 自动建议）一起发出。
            flushed = await self.gal_mode.enqueue(message_content, reply_message_id, token_cost)
            if flushed is not None:
                await self._deliver_message(flushed.content, flushed.reply_message_id, flushed.token_cost)
            return await self.session.text("message.sent_queued")
        return await self._send_and_report(message_content, reply_message_id, token_cost, enhanced=enhanced)

    async def _send_and_report(
        self,
        message_content: str,
        reply_message_id: str | None,
        token_cost: int,
        enhanced: bool = False,
    ) -> str:
        """发送消息并把发送结果反馈给模型"""
        sent_msg_id = await self._deliver_message(message_content, reply_message_id, token_cost)
        return await self.session.text(
            "message.sent",
            sent_msg_id,
            len(message_content),
            self.consecutive_message_count,
            (
                await self.session.text("message.token", self.token_bucket.get(), token_cost)
                if self.session.get_session_type() == "group"
                else ""
            ),
        ) + (await self.session.text("message.enhanced", message_content) if enhanced else "")

    async def _is_admin_feature_enabled(self) -> bool:
        """当前会话的群管理功能是否已开启（群聊 + 开关打开 + Moonlark 是管理员）"""
        try:
            if self.session.get_session_type() != "group":
                return False
        except Exception:
            return False
        return await is_group_admin_feature_enabled(getattr(self.session, "session_id", ""))

    async def delete_message(self, message_id: str) -> str:
        """撤回自己发出的一条消息，并退还它实际消耗的 Token

        说错话时应该撤回重发，而不是再补一条更正：撤回后这条消息既不会留在平台上，
        也不会留在会话的展示记录里。通常只能撤回本会话中自己发送的消息（消息 ID 来自
        ``send_message`` 的返回值）；群管理功能开启后，也可以撤回本群成员发送的消息。

        Args:
            message_id: 要撤回的消息 ID

        Returns:
            操作结果
        """
        message_id = str(message_id).strip()
        sent_message = self.openai_messages.context.find_sent_message(message_id)
        refund = self.sent_message_refunds.get(message_id)
        is_member_message = False
        if sent_message is None and refund is None:
            member_message = self.openai_messages.context.find_member_message(message_id)
            if member_message is None or not await self._is_admin_feature_enabled():
                return await self.session.text("message.delete_not_found")
            is_member_message = True

        try:
            deleted = await self._delete_platform_message(message_id)
        except Exception as e:
            logger.exception(f"[Chat] 撤回消息 {message_id} 失败: {e}")
            return await self.session.text("message.delete_error", str(e))
        if not deleted:
            return await self.session.text("message.delete_failed")

        if is_member_message:
            # 撤回群成员消息不退 Token，也不删除其对话上下文记录
            return await self.session.text("message.deleted")

        self.sent_message_refunds.pop(message_id, None)
        if refund:
            self.token_bucket.add(refund)
        await self.openai_messages.remove_sent_message(message_id)

        result = await self.session.text("message.deleted")
        if refund:
            result += await self.session.text(
                "message.delete_refunded",
                round(refund, 2),
                round(self.token_bucket.get(), 2),
            )
        return result

    async def _resolve_group_member_id(self, nickname: str) -> tuple[Optional[str], Optional[str]]:
        """把群友昵称解析成当前适配器的成员 ID；失败时返回错误文案"""
        nickname = str(nickname or "").strip().lstrip("@")
        if not nickname:
            return None, await self.session.text("tools_desc.mute_member.user_not_found", nickname)
        users = await self.session.get_users()
        member_id = users.get(nickname)
        if member_id is None and nickname in users.values():
            member_id = nickname
        if not member_id:
            return None, await self.session.text("tools_desc.mute_member.user_not_found", nickname)
        return str(member_id), None

    async def mute_member(self, nickname: str, duration_minutes: int = 10) -> str:
        """禁言群成员（需要群管理功能已开启）

        Args:
            nickname: 要禁言的群友昵称
            duration_minutes: 禁言时长（分钟），默认 10，最长 30 天

        Returns:
            操作结果
        """
        if not await self._is_admin_feature_enabled():
            return await self.session.text("tools_desc.mute_member.admin_disabled")
        try:
            minutes = int(duration_minutes)
        except (TypeError, ValueError):
            return await self.session.text("tools_desc.mute_member.invalid_duration")
        if minutes <= 0:
            return await self.session.text("tools_desc.mute_member.invalid_duration")
        minutes = min(minutes, 30 * 24 * 60)
        member_id, error_text = await self._resolve_group_member_id(nickname)
        if member_id is None:
            return error_text or await self.session.text("tools_desc.mute_member.user_not_found", nickname)
        try:
            await mute_group_member(
                self.session.bot,
                get_adapter_group_id(self.session),
                member_id,
                minutes * 60,
            )
        except Exception as e:
            logger.exception(f"[Chat] 禁言群成员 {nickname} 失败: {e}")
            return await self.session.text("tools_desc.mute_member.failed", str(e))
        return await self.session.text("tools_desc.mute_member.success", nickname, minutes)

    async def unmute_member(self, nickname: str) -> str:
        """解除群成员禁言（需要群管理功能已开启）

        Args:
            nickname: 要解除禁言的群友昵称

        Returns:
            操作结果
        """
        if not await self._is_admin_feature_enabled():
            return await self.session.text("tools_desc.unmute_member.admin_disabled")
        member_id, error_text = await self._resolve_group_member_id(nickname)
        if member_id is None:
            return error_text or await self.session.text("tools_desc.mute_member.user_not_found", nickname)
        try:
            await unmute_group_member(
                self.session.bot,
                get_adapter_group_id(self.session),
                member_id,
            )
        except Exception as e:
            logger.exception(f"[Chat] 解除群成员 {nickname} 禁言失败: {e}")
            return await self.session.text("tools_desc.unmute_member.failed", str(e))
        return await self.session.text("tools_desc.unmute_member.success", nickname)

    async def _delete_platform_message(self, message_id: str) -> bool:
        """调用平台接口删除一条消息；当前适配器不支持时返回 ``False``"""
        bot = self.session.bot
        if isinstance(bot, OB11Bot):
            await bot.delete_msg(message_id=int(message_id))
            return True
        if isinstance(bot, QQBot):
            if self.session.get_session_type() == "group":
                group_openid = get_adapter_group_id(self.session)
                await bot.delete_group_message(group_openid=str(group_openid), message_id=message_id)
            else:
                await bot.delete_c2c_message(openid=str(self.session.target.id), message_id=message_id)
            return True
        return False

    async def deliver_buffered_message(self, message: BufferedMessage, suggestions: list[str]) -> None:
        """发出缓存中的最后一条消息（QQ 官方私聊附带自动建议）"""
        try:
            await self._deliver_message(
                message.content,
                message.reply_message_id,
                message.token_cost,
                suggestions=suggestions,
            )
        except Exception as e:
            logger.exception(f"发送缓存消息失败，回退为普通消息: {e}")
            await self._deliver_message(message.content, None, message.token_cost)

    async def _deliver_message(
        self,
        message_content: str,
        reply_message_id: str | None,
        token_cost: int,
        *,
        suggestions: list[str] | None = None,
    ) -> str:
        """实际发送一条消息并写入上下文，返回平台消息 ID

        QQ 官方机器人私聊会通过 ``suggest_prompt`` 附带自动建议（备选回复）；
        平台或会话不支持自动建议时退回普通消息。
        """
        target = self.session.target
        bot = self.session.bot
        if reply_message_id is not None:
            reply_message_id = str(reply_message_id)
        is_qq_bot = isinstance(bot, QQBot)
        suggest_prompt = build_suggest_prompt(suggestions or [])
        if is_qq_bot and suggest_prompt and isinstance(target, Target) and target.private and not target.channel:
            try:
                sent_msg_id = await self._send_c2c_with_suggestions(
                    message_content,
                    reply_message_id,
                    suggest_prompt,
                    target,
                )
                return await self._record_delivered_message(
                    message_content,
                    reply_message_id,
                    token_cost,
                    sent_msg_id,
                )
            except ActionFailed as e:
                if reply_message_id is not None and getattr(e, "code", None) == 40034005:
                    # 回复消息 msg_id 已过期：去掉 reply 后重试，保留自动建议
                    return await self._deliver_message(
                        message_content,
                        None,
                        token_cost,
                        suggestions=suggestions,
                    )
                logger.warning(f"发送带自动建议的消息失败，回退为普通消息: {e}")
            except Exception as e:
                logger.warning(f"发送带自动建议的消息失败，回退为普通消息: {e}")
            # 已经尝试过自动建议且失败，后面的普通发送不要再重试自动建议
            suggestions = None
        message = await self.session.format_message(message_content)
        if reply_message_id is not None:
            message = message.reply(reply_message_id)
        # QQ 官方机器人适配器特殊处理：设置 msg_seq 防止消息去重
        # 见 https://github.com/AstrBotDevs/AstrBot/issues/4382
        if isinstance(target, Target) and bot.adapter.get_name() == "QQ" and "qq.reply_seq" not in target.extra:
            target.extra["qq.reply_seq"] = random.randint(1, 1000000)
        try:
            receipt = await message.send(target=target, bot=bot)
        except ActionFailed as e:
            # 回复消息 msg_id 已过期等错误：去掉 reply 后重试
            # 注意：code 仅 QQ 适配器提供，其他适配器没有该字段
            if reply_message_id is not None and getattr(e, "code", None) == 40034005:
                return await self._deliver_message(
                    message_content,
                    None,
                    token_cost,
                    suggestions=suggestions,
                )
            raise
        # 兼容处理：msg_ids[0] 可能是 dict 或 pydantic model
        msg_first = receipt.msg_ids[0]
        if isinstance(msg_first, dict):
            message_id = msg_first.get("message_id", "")
            sent_msg_id = msg_first.get("message_id")
        else:
            message_id = getattr(msg_first, "id", "")
            sent_msg_id = getattr(msg_first, "id", None)
        return await self._record_delivered_message(
            message_content,
            reply_message_id,
            token_cost,
            sent_msg_id or message_id or "",
        )

    async def _send_c2c_with_suggestions(
        self,
        message_content: str,
        reply_message_id: str | None,
        suggest_prompt: list[dict[str, str]],
        target: Target,
    ) -> str:
        """通过 QQ 官方「发送单聊消息」接口发送带自动建议的文本消息"""
        formatted = await self.session.format_message(message_content)
        content = formatted.extract_plain_text()
        if not content:
            raise ValueError("消息正文为空，无法附带自动建议")
        if "qq.reply_seq" not in target.extra:
            target.extra["qq.reply_seq"] = random.randint(1, 1000000)
        reply_seq = target.extra.get("qq.reply_seq")
        if isinstance(reply_seq, int):
            # 与适配器的消息序号一致：每条消息发送前递增，避免相同的 msg_id 被判重
            reply_seq += 1
            target.extra["qq.reply_seq"] = reply_seq
        else:
            reply_seq = None
        data = await send_c2c_message(
            self.session.bot,
            str(target.id),
            content,
            suggest_prompt=suggest_prompt,
            msg_id=str(target.source) if target.source else None,
            msg_seq=reply_seq,
            message_reference=str(reply_message_id) if reply_message_id is not None else None,
        )
        message_id = data.get("id")
        return str(message_id) if message_id else ""

    async def _record_delivered_message(
        self,
        message_content: str,
        reply_message_id: str | None,
        token_cost: int,
        message_id: str,
    ) -> str:
        """发送成功后的计费、计时与上下文记录，返回平台消息 ID"""
        token_refund = 0.0
        if token_cost > 0:
            token_before = self.token_bucket.get()
            self.token_bucket.consume(token_cost)
            # 记下实际扣掉的量：Token 池有下限，名义花费可能并没有全部扣到
            token_refund = token_before - self.token_bucket.get()
        self.session.last_activate = datetime.now()
        self.consecutive_message_count += 1
        # 记录回应用时（使用 reply_message_id 查找对应的原消息）
        self._record_reply_timing(reply_message_id)
        # 记录 Moonlark 自己发送的消息到缓存（只用于展示，模型自己的输出由工具调用表示）
        await self._record_sent_message(message_content, message_id or "")
        # 记住这条消息实际花了多少 Token，delete_message 撤回时原样退还
        self._remember_sent_message(message_id or "", token_refund)
        return message_id or ""

    def _remember_sent_message(self, message_id: str, refund: float) -> None:
        """记录一条已发送消息的 Token 退还量（消息 ID 为空时忽略）"""
        # OneBot 适配器返回的 message_id 是整数，统一按字符串存，
        # 模型传回来的消息 ID 也要能用同一个键查到
        message_id = str(message_id).strip()
        if not message_id:
            return
        self.sent_message_refunds[message_id] = refund
        # 只保留最近的消息，避免为了撤回留一整天的记录
        while len(self.sent_message_refunds) > self.SENT_MESSAGE_REFUND_LIMIT:
            self.sent_message_refunds.pop(next(iter(self.sent_message_refunds)))

    async def _record_sent_message(self, message_content: str, message_id: str) -> None:
        """把已经发出的消息写入上下文（只用于展示，不进入 LLM 消息列表）"""
        self_msg: CachedMessage = {
            "content": message_content,
            "nickname": "Moonlark",
            "send_time": datetime.now(),
            "user_id": "",
            "platform_user_id": "",
            "self": True,
            "message_id": message_id,
            "images": [],
            "to_me": False,
            "triggered_reply": False,
        }
        await self.openai_messages.append_assistant_message(
            message_content,
            data=serialize_cached_message(self_msg),
        )
        await self.session.on_cache_posted()
        from ..utils.daily_stats import record_bot_chat_reply

        stat_uid = await self._resolve_stat_user_id()
        if stat_uid:
            await record_bot_chat_reply(
                stat_uid,
                is_private=_is_private_session(getattr(self, "session", None)),
            )

    def _record_reply_timing(self, reply_message_id: str | None = None) -> None:
        """记录回应用时（从 reply_message_id 对应的消息到发送回复的时间）"""
        # 如果提供了 reply_message_id，查找对应的消息
        if reply_message_id is not None:
            for msg in self.session.cached_messages:
                if msg.get("message_id") == reply_message_id and not msg.get("self", False):
                    send_time = msg.get("send_time")
                    if send_time is not None:
                        reply_time_ms = (datetime.now() - send_time).total_seconds() * 1000
                        timing_stats_manager.record_reply_time(self.session.session_id, reply_time_ms)
                    return

    async def apply_unlimited_tokens(self, reason: str, message_count: int) -> str:
        if self.session.get_session_type() != "group":
            return await self.session.text("apply_unlimited_tokens.group_only")

        if self.unlimited_tokens_active:
            return await self.session.text("apply_unlimited_tokens.already_active", self.unlimited_tokens_remaining)

        message_count = max(1, min(message_count, 10))

        from ..utils.decision_judge import review_unlimited_tokens

        result = await review_unlimited_tokens(self.session, reason, message_count, self.token_bucket.get())
        if result is None:
            return await self.session.text("apply_unlimited_tokens.review_error")

        if result.approved:
            self.unlimited_tokens_remaining = message_count
            self.unlimited_tokens_active = True
            logger.info(f"Unlimited tokens approved: {message_count} messages, reason: {reason}")
            return await self.session.text("apply_unlimited_tokens.approved", message_count, result.reason)

        logger.info(f"Unlimited tokens denied: reason: {reason}, denial: {result.reason}")
        return await self.session.text("apply_unlimited_tokens.denied", result.reason)

    def build_message_content(self, msg_str: str, images: list[bytes]) -> list:
        """把文本与图片组装成传给 OpenAI SDK 的 content"""
        # 群名片与消息正文都可能带 NUL（U+0000）：它会让网关把整次请求的请求体写成
        # {"message": "invalid text"} 占位，而且对话内容里本来也不需要它。
        content: list = [
            {"type": "text", "text": strip_nul(msg_str)},
        ]
        for img in images:
            part = try_build_image_part(img)
            if part is None:
                # 非法或模型不支持的图片直接丢弃，避免上游因单张图片拒绝整轮请求
                logger.warning("跳过无法送入模型的图片（格式不受支持或内容损坏）")
                continue
            content.append(part)
        return content

    async def process_messages(
        self,
        msg_dict: CachedMessage,
        trigger_mode: Literal["none", "probability", "all"],
    ) -> None:
        # 下一条消息到来时若 OpenAI 缓存已超过预期 TTL，先按旧策略滑动窗口并重置上下文
        try:
            await self.maybe_reset_expired_context()
        except Exception as e:
            logger.warning(f"[Heartbeat] 检查 TTL 过期上下文失败: {e}")
        async with get_session() as session:
            r = await session.get(ChatGroup, {"group_id": self.session.session_id})

            # Check for blocked user
            blocked_user = r and msg_dict["user_id"] in json.loads(r.blocked_user)

            # Check for blocked keywords
            blocked_keyword = False
            if r:
                keywords = json.loads(r.blocked_keyword)
                content = msg_dict.get("content", "")
                if isinstance(content, str):
                    for keyword in keywords:
                        if keyword in content:
                            blocked_keyword = True
                            break

            self.blocked = blocked_user or blocked_keyword

        msg_str = generate_message_string(msg_dict)
        if not self.blocked:
            msg_str += await self.generate_additional_prompt(
                msg_str,
                msg_dict["user_id"],
                msg_dict.get("fake_rich_text", []),
                nickname=msg_dict["nickname"],
                sender_is_bot=bool(msg_dict.get("is_bot", False)),
            )
            msg_dict["mq_text"] = msg_str

        # 被拦截的消息只作为展示记录进入上下文，不会送给模型
        await self.openai_messages.append_user_message_with_data(
            self.build_message_content(msg_str, msg_dict["images"]),
            serialize_cached_message(msg_dict),
            sub_type="message",
            trigger_type=trigger_mode,
            timestamp=msg_dict["send_time"],
            display_only=self.blocked,
        )

        if not self.blocked and not msg_dict["self"]:
            content = msg_dict.get("content", "")
            # 机器人的发言不计入触发概率：否则它刷屏后，下一条真人消息会直接命中高概率
            if isinstance(content, str) and content and not msg_dict.get("is_bot", False):
                cleaned = re.sub(r"\[.*?\]", "", content)
                cleaned = re.sub(r"\s+", " ", cleaned).strip()
                self.session.accumulated_text_length += len(cleaned)
                if msg_dict.get("user_id"):
                    from ..utils.daily_stats import record_user_chat_message

                    self._last_active_user_id = msg_dict["user_id"]
                    await record_user_chat_message(
                        msg_dict["user_id"],
                        is_private=_is_private_session(getattr(self, "session", None)),
                        char_count=len(cleaned),
                        mentioned=bool(msg_dict.get("to_me", False)),
                        when=msg_dict.get("send_time"),
                    )
            logger.debug(f"Accumulated text length: {self.session.accumulated_text_length}")

            # 通知 MoonlarkMain 收到消息（更新 SleepController 的 last_message_time）
            from .ego.moonlark_main import moonlark_main

            moonlark_main.on_message_received()
            # 机器人的发言不计入待定笔记的累积消息数
            if not msg_dict.get("is_bot", False):
                self.pending_note_message_count += 1

    def get_message_content_list(self) -> list[str]:
        l = []
        for msg in self.openai_messages.messages:
            if isinstance(msg, dict):
                if "content" in msg and msg["role"] == "user":
                    l.append(str(msg["content"]))
            elif hasattr(msg, "content"):
                l.append(str(msg.content))
        return l

    async def _get_user_profiles(self) -> list[str]:
        """根据昵称获取用户的 profile 信息"""
        profiles = []
        seen_nicknames: set[str] = set()
        async with get_session() as session:
            for msg in self.session.cached_messages:
                if msg["self"] or msg["nickname"] in seen_nicknames:
                    continue
                seen_nicknames.add(msg["nickname"])
                nickname = msg["nickname"]
                user_id = msg["user_id"]  # 使用主账户ID用于数据库查询
                if not (profile := await session.get(UserProfile, {"user_id": user_id})):
                    profile = await self.session.text("prompt_group.user_profile_not_found")
                    is_profile_found = False
                else:
                    profile = profile.profile_content
                    is_profile_found = True
                if isinstance(self.session.bot, OB11Bot):
                    try:
                        member_info = await self.session.get_user_info(user_id)
                    except Exception:
                        member_info = None
                else:
                    member_info = None
                user = await get_user(user_id)
                fav = user.get_display_fav()
                fav_level = await user.get_fav_level()
                if member_info:
                    profiles.append(
                        await self.session.text(
                            "prompt_group.group_member_info",
                            nickname,
                            member_info["role"],
                            member_info["sex"],
                            fav,
                            fav_level,
                            datetime.fromtimestamp(member_info["join_time"]).strftime("%Y-%m-%d"),
                            profile,
                        ),
                    )
                elif fav > 0 or is_profile_found:
                    profiles.append(
                        await self.session.text("prompt_group.member_info", nickname, fav, fav_level, profile),
                    )
        return profiles

    async def generate_note_text(self, notes) -> str:
        async def format_note(note):
            created_time = datetime.fromtimestamp(note.created_time).strftime("%y-%m-%d")
            return await self.session.text("prompt.note.format", note.content, note.id, created_time)

        note_lines = [await format_note(note) for note in notes]
        note_lines = await self.filter_info_lines(note_lines)
        return "\n".join(note_lines) if notes else await self.session.text("prompt.note.none")

    async def generate_additional_prompt(
        self,
        message_str: str,
        sender_id: str,
        fake_rich_text: Optional[list[str]] = None,
        nickname: Optional[str] = None,
        sender_is_bot: bool = False,
    ) -> str:
        note_manager = await get_context_notes(self.session.session_id)
        sender = await get_user(sender_id)
        # 「聊天中出现」包括消息文本与发送者昵称；优先使用消息自带的群名片/昵称
        notes, notes_from_other_group = await note_manager.filter_note(message_str, nickname or sender.get_nickname())
        notes.extend(notes_from_other_group)
        status_manager = get_status_manager()
        mood, mood_reason = status_manager.get_status()
        mood_text = await self.session.text(f"status.mood.{mood.value}")
        from .ego import moonlark_main

        current_time = await self.session.text("prompt_group.time", datetime.now().isoformat())
        state = await self.session.text(
            "prompt_group.state",
            mood_text,
            status_manager.get_mood_retention(),
            mood_reason,  # en_us / zh_tw 文案仍保留原因占位，多传的参数会被忽略
        )

        tiredness = round(moonlark_main.sleep_controller.tiredness * 100)

        return await get_message_text(
            "chat_message.md.jinja",
            current_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            token=round(self.token_bucket.get(), 2) if self.session.get_session_type() == "group" else None,
            nickname=sender.get_nickname(),
            display_fav=sender.get_display_fav(),
            fav_level=await sender.get_fav_level(),
            note_text=await self.generate_note_text(notes),
            tiredness=tiredness,
            state=state,
            pending_notes=None,
            fake_rich_text=fake_rich_text or None,
            sender_is_bot=sender_is_bot,
        )

    async def filter_info_lines(self, lines: list[str]) -> list[str]:
        return [line for line in lines if not await self.is_additional_info_line_showed(line)]

    def _normalize_line(self, text: str) -> str:
        """归一化行文本：去除时间戳前缀并解码 HTML 实体"""
        # 去除 [ISO时间戳] 前缀
        result = text
        if result.startswith("[") and "] " in result:
            result = result.split("] ", 1)[1]
        return html.unescape(result)

    async def is_additional_info_line_showed(self, line: str) -> bool:
        norm_line = self._normalize_line(line)
        # 不要在这里拿 fetcher_lock：它在整个 LLM 请求期间都被持有，逐行加锁会把
        # 新消息的解析卡到请求结束为止。messages 属性本身就是快照列表，直接遍历即可。
        for message in self.openai_messages.messages:
            content = message.get("content") if isinstance(message, dict) else getattr(message, "content", None)
            if content is None:
                continue
            if isinstance(content, str):
                if norm_line in self._normalize_line(content):
                    return True
            elif isinstance(content, list):
                for part in content:
                    text = part.get("text") if isinstance(part, dict) else getattr(part, "text", None)
                    if text and isinstance(text, str) and norm_line in self._normalize_line(text):
                        return True
        return False

    async def generate_event_additional_info(self) -> str:
        """生成事件的 additional_info，包含当前状态（群聊额外包含剩余 Token）"""
        from .ego import moonlark_main

        status_manager = get_status_manager()
        mood, mood_reason = status_manager.get_status()
        mood_text = await self.session.text(f"status.mood.{mood.value}")

        state = await self.session.text(
            "prompt_group.state",
            mood_text,
            status_manager.get_mood_retention(),
            mood_reason,  # en_us / zh_tw 文案仍保留原因占位，多传的参数会被忽略
        )

        tiredness = round(moonlark_main.sleep_controller.tiredness * 100)

        # Token 池只在群聊中生效，私聊的 additional_info 不展示剩余 Token
        if self.session.get_session_type() == "group":
            additional_info = await self.session.text(
                "prompt.event_additional_info",
                round(self.token_bucket.get(), 2),
                state,
                tiredness,
            )
        else:
            additional_info = await self.session.text(
                "prompt.event_additional_info_private",
                state,
                tiredness,
            )

        return additional_info

    async def get_interaction_mode(self) -> str:
        async with get_session() as db_session:
            group_config = await db_session.get(ChatGroup, {"group_id": self.session.session_id})
            if group_config:
                return group_config.interaction_mode
        return "standard"

    async def is_intimate_interaction_prompt_beta_enabled(self) -> bool:
        """读取用户的 larkuser 设置 intimate_interaction_prompt_beta（默认 False）

        仅私聊生效，群聊恒为 False。设置存放在主账号的 UserData.config 中，
        因此需要先把会话持有的适配器原始 user id 映射回主账号（子账号场景）。
        """
        if self.session.get_session_type() != "private":
            return False
        adapter_user_id = getattr(self.session, "adapter_user_id", None)
        if not adapter_user_id:
            return False
        user = await get_user(await get_main_account(str(adapter_user_id)))
        return bool(user.get_config_key("intimate_interaction_prompt_beta", default=False))

    async def is_private_face_to_face_enabled(self) -> bool:
        """读取用户的 larkuser 设置 private_face_to_face（默认 False）

        仅私聊生效。该开关目前没有用户指令入口，留给后续设置入口/管理端写入；
        开启后 System Prompt 会切换到「面对面」场景。
        """
        if self.session.get_session_type() != "private":
            return False
        adapter_user_id = getattr(self.session, "adapter_user_id", None)
        if not adapter_user_id:
            return False
        user = await get_user(await get_main_account(str(adapter_user_id)))
        return bool(user.get_config_key("private_face_to_face", default=False))

    async def generate_system_prompt(self) -> OpenAIMessage:
        is_private = self.session.get_session_type() == "private"
        # Gemini 模式下图片除了内嵌进上下文，还可能因为安全策略被拦下、替换成
        # 「[图片(图片ID): 描述]」文本（见 MessageQueue.handle_blocked_images），
        # 所以 System Prompt 需要同时定义这两种图片格式
        dual_image_format = self.ENABLE_EMBEDDED_IMAGE and await get_model_provider(self.session.session_id) == "gemini"
        return await get_message(
            "system",
            "chat.md.jinja",
            image_placeholder=self.ENABLE_EMBEDDED_IMAGE,
            dual_image_format=dual_image_format,
            is_group_session=not is_private,
            is_private=is_private,
            session_nickname=getattr(self.session, "nickname", None),
            interaction_mode=await self.get_interaction_mode(),
            intimate_interaction_prompt_beta=await self.is_intimate_interaction_prompt_beta_enabled(),
            private_face_to_face=await self.is_private_face_to_face_enabled(),
            reaction_supported=not is_private and self.session.is_napcat_bot(),
        )

    async def generate_session_info(self) -> str:
        """生成会话信息（紧随 system prompt 注入，仅在会话创建/重置时生成）

        包含：会话名称、当前日期与星期、所在地每日天气（已配置时）、
        群聊会话的最近发言者与主人存在指示、此前的事件（前一天 0:00 至今）
        与当天的背景意图。
        """
        try:
            from ..utils.session_metadata import build_group_session_metadata
            from ..utils.weather import get_cached_daily_weather_text, get_weekday_text

            parts = []
            if self.session.get_session_type() == "group":
                session_name = (await self.session.get_session_name()) or "未知名称群聊"
                parts.append(f"会话名称：{session_name}")
                group_metadata = await build_group_session_metadata(self.session.session_id)
                if group_metadata:
                    parts.append("\n".join(group_metadata))
                try:
                    announcement_text = await get_announcement_meta_text(self.session.session_id)
                    if announcement_text:
                        parts.append(f"群公告摘要：\n{announcement_text}")
                except Exception as e:
                    logger.debug(f"读取群公告缓存失败: {e}")
            now = datetime.now()
            parts.append(f"当前日期：{now.strftime('%Y-%m-%d')} {get_weekday_text(now)}")
            # 天气从 LocalStore 缓存读取，每天第一次获取时刷新
            weather_text = await get_cached_daily_weather_text()
            if weather_text:
                parts.append(f"今日天气：{weather_text}")

            from .ego.moonlark_main import moonlark_main

            context = await moonlark_main.get_session_context(self.session.session_id)
            if context:
                parts.append(context)
            return "\n\n".join(parts)
        except Exception as e:
            logger.debug(f"生成会话信息失败: {e}")
            return ""

    async def handle_recall(self, message_id: str, message_content: str) -> None:
        await self.session.add_event(
            await self.session.text(
                "prompt.recall",
                message_id,
                message_content,
            ),
            "probability",
        )

    async def handle_poke(self, operator_name: str, target_name: str, to_me: bool) -> None:
        if to_me:
            now = time.monotonic()
            probability = self.get_poke_trigger_probability(now)
            triggered = probability >= 1.0 or random.random() < probability  # nosec B311
            self.record_poke(now)
            await self.session.add_event(
                await self.session.text("prompt.poke.to_me", operator_name),
                "all" if triggered else "none",
            )
            logger.debug(
                f"戳一戳触发概率: {probability:.2%} (窗口内已戳 {len(self._recent_poke_timestamps)} 次), "
                f"本次{'触发' if triggered else '不触发'}响应",
            )
            self.token_bucket.add(0.5)
            # 注意：由于现在事件是异步处理的，blocked 标志不再需要在 poke 中设置
            # 事件会在 get_message 中被处理并直接生成回复
        else:
            await self.session.add_event(
                await self.session.text(
                    "prompt.poke.to_other",
                    operator_name,
                    target_name,
                ),
                "probability",
            )

    def _prune_recent_poke_timestamps(self, now: float) -> None:
        """移除超出冷却窗口的戳一戳记录"""
        cutoff = now - config.poke_cooldown_seconds
        self._recent_poke_timestamps = [timestamp for timestamp in self._recent_poke_timestamps if timestamp > cutoff]

    def get_poke_trigger_probability(self, now: Optional[float] = None) -> float:
        """计算本次戳一戳（指向机器人）触发回复的概率

        同一会话冷却窗口内第一次被戳必定触发（概率 1），之后每次被戳概率乘以
        ``config.poke_cooldown_decay``，超时记录自动过期。
        """
        if config.poke_cooldown_seconds <= 0:
            return 1.0
        now = time.monotonic() if now is None else now
        self._prune_recent_poke_timestamps(now)
        decay = min(max(config.poke_cooldown_decay, 0.0), 1.0)
        return decay ** len(self._recent_poke_timestamps)

    def record_poke(self, now: Optional[float] = None) -> None:
        """记录一次指向机器人的戳一戳，用于同一会话的冷却判定"""
        if config.poke_cooldown_seconds <= 0:
            return
        now = time.monotonic() if now is None else now
        self._prune_recent_poke_timestamps(now)
        self._recent_poke_timestamps.append(now)

    async def handle_reaction(
        self,
        message_string: str,
        operator_name: str,
        emoji_id: str,
        message_sender_is_bot: bool = True,
        message_sender_name: str = "",
    ) -> None:
        self.token_bucket.add(0.5)
        if message_sender_is_bot:
            event_text = await self.session.text(
                "prompt.reaction",
                operator_name,
                message_string,
                QQ_EMOJI_MAP[emoji_id],
            )
        else:
            event_text = await self.session.text(
                "prompt.reaction_other",
                operator_name,
                message_sender_name,
                message_string,
                QQ_EMOJI_MAP[emoji_id],
            )
        await self.session.add_event(event_text, "probability")

    def _format_pending_notes_for_event(self) -> str:
        """把当前待定笔记渲染成供记忆整理事件使用的列表"""
        lines = []
        for note_id, note in self.pending_notes.items():
            line = f"- #{note_id}: {note['content']}"
            if note.get("keywords"):
                line += f"（关键词: {note['keywords']}）"
            if note.get("name"):
                line += f"（来源: {note['name']}）"
            lines.append(line)
        return "\n".join(lines)

    async def _build_memory_round_event(self) -> str:
        """构造记忆整理轮次的事件文本（包含待定笔记列表）"""
        event_text = await self.session.text(
            "pending_note.organize_event",
            self._format_pending_notes_for_event(),
        )
        return await self.session.text(
            "prompt.event_template",
            datetime.now().strftime("%H:%M:%S"),
            event_text,
            "",
        )

    def record_memory_round_note(self, note: Any) -> None:
        """记忆整理轮次中记录新建的笔记，供结束后推送结果事件"""
        if not self._memory_round_active:
            return
        content = note.get("content") if isinstance(note, dict) else getattr(note, "content", None)
        if not content:
            return
        note_id = note.get("id") if isinstance(note, dict) else getattr(note, "id", None)
        self._memory_round_added_notes.append({"content": str(content), "id": note_id})

    async def post_pending_note_result(self, added_notes: list[dict[str, Any]]) -> None:
        """把记忆整理结果作为事件推送到原会话（trigger mode 为 none）"""
        if added_notes:
            lines = "\n".join(f"- {note['content']}" for note in added_notes)
            text = await self.session.text("pending_note.organize_result", len(added_notes), lines)
        else:
            text = await self.session.text("pending_note.organize_result_none")
        await self.session.post_event(text, "none")

    async def is_pending_note_due(self, now: Optional[datetime] = None) -> bool:
        """判断当前是否满足待定笔记的自动触发条件

        需要同时满足：距上次分析后累计至少 ``PENDING_NOTE_MESSAGE_THRESHOLD`` 条真人
        消息、会话空闲时间（距上次消息/事件/回复）达到 provider 滑动窗口触发时间的
        90%。会话有排队消息、正在处理、或已有请求/整理轮次在跑时不触发。
        """
        if not self.enabled:
            return False
        if self.pending_note_message_count < self.PENDING_NOTE_MESSAGE_THRESHOLD:
            return False
        if self._pending_note_cycle_scheduled or self._pending_note_cycle_lock.locked():
            return False
        if self.openai_messages.context.locked or self.openai_messages.fetcher_lock.locked():
            return False
        if self._message_processing or self.session.message_queue:
            return False
        now = now or datetime.now()
        idle_seconds = (now - self.session.last_activate).total_seconds()
        window_seconds = await get_sliding_window_idle_seconds(self.session.session_id)
        if window_seconds is None:
            return False
        return idle_seconds >= window_seconds * self.PENDING_NOTE_IDLE_RATIO

    async def maybe_start_pending_note_cycle(self) -> bool:
        """满足条件时启动一次后台的待定笔记生成 + 记忆整理轮次

        OpenAI 路径改由缓存 heartbeat（见 ``maybe_start_cache_heartbeat``）触发记忆
        整理，不再使用这里按空闲比例触发的旧逻辑；Gemini 路径保持不变。
        """
        if uses_cache_heartbeat(await get_model_provider(self.session.session_id)):
            return False
        if self._pending_note_cycle_scheduled or not await self.is_pending_note_due():
            return False
        self._pending_note_cycle_scheduled = True
        self._pending_note_cycle_task_handle = asyncio.create_task(self._run_pending_note_cycle_task())
        return True

    async def _run_pending_note_cycle_task(self) -> None:
        try:
            await self.run_pending_note_cycle()
        finally:
            self._pending_note_cycle_scheduled = False

    # ------------------------------------------------------------------
    # OpenAI 缓存 heartbeat
    # ------------------------------------------------------------------

    def _is_moonlark_sleeping(self) -> bool:
        from .ego import moonlark_main

        return bool(moonlark_main.state.get("sleep_mode"))

    async def is_cache_heartbeat_due(self, now: Optional[datetime] = None) -> bool:
        """当前是否应该为 OpenAI 上下文发送缓存心跳

        只在以下条件同时满足时触发：上下文至少发出过一次请求、距上次请求达到
        heartbeat 间隔但没有超过预期 TTL、Moonlark 不在睡眠、没有正在处理/排队的
        消息、上下文与 fetcher 空闲、且连续无新消息的 heartbeat 次数未达上限。
        """
        if not self.enabled:
            return False
        if self._heartbeat_scheduled or self._pending_note_cycle_scheduled:
            return False
        if self._pending_note_cycle_lock.locked():
            return False
        if self.openai_messages.context.locked or self.openai_messages.fetcher_lock.locked():
            return False
        if self._message_processing or self.session.message_queue:
            return False
        if self._is_moonlark_sleeping():
            return False
        provider = await get_model_provider(self.session.session_id)
        if not uses_cache_heartbeat(provider):
            return False
        last_request = await self.openai_messages.context.last_request_time()
        if last_request is None:
            return False
        now = now or datetime.now()
        idle_seconds = (now - last_request).total_seconds()
        if idle_seconds < OPENAI_HEARTBEAT_INTERVAL_SECONDS:
            return False
        # 已经超过预期 TTL：心跳来不及保鲜，等下一批消息来时重置上下文
        if idle_seconds > OPENAI_CACHE_TTL_SECONDS:
            return False
        message_counter = int(getattr(self.session, "message_cache_counter", 0))
        if message_counter != self._heartbeat_last_message_counter:
            self._heartbeat_last_message_counter = message_counter
            self._heartbeat_silent_count = 0
        return self._heartbeat_silent_count < OPENAI_HEARTBEAT_MAX_SILENT_COUNT

    async def maybe_start_cache_heartbeat(self) -> bool:
        """满足条件时启动一次后台缓存心跳"""
        if self._heartbeat_scheduled or not await self.is_cache_heartbeat_due():
            return False
        self._heartbeat_scheduled = True
        self._heartbeat_task_handle = asyncio.create_task(self._run_cache_heartbeat_task())
        return True

    async def _run_cache_heartbeat_task(self) -> None:
        try:
            await self.run_cache_heartbeat()
        finally:
            self._heartbeat_scheduled = False

    async def should_consolidate_memory_on_heartbeat(self) -> bool:
        """本次 heartbeat 是否顺带做记忆整理

        累计至少 ``PENDING_NOTE_MESSAGE_THRESHOLD`` 条真人消息时立即整理；消息较少
        或还有未成功的待定笔记时，每 ``OPENAI_HEARTBEAT_MEMORY_EVERY`` 次 heartbeat
        最多整理一次，避免每次 heartbeat 都要求模型整理记忆。
        """
        if self.pending_note_message_count >= self.PENDING_NOTE_MESSAGE_THRESHOLD:
            return True
        if self.pending_note_message_count <= 0 and not self.pending_notes:
            return False
        return self._heartbeat_since_memory >= OPENAI_HEARTBEAT_MEMORY_EVERY - 1

    async def run_cache_heartbeat(self) -> bool:
        """执行一次缓存 heartbeat（必要时合并记忆整理）

        Returns:
            是否成功完成一次发往 provider 的请求
        """
        if self._is_moonlark_sleeping():
            return False
        memory_succeeded = False
        if await self.should_consolidate_memory_on_heartbeat():
            # push_result=False：结果事件本身会进入上下文并重置「无新消息」计数，不能推
            result = await self.run_pending_note_cycle(push_result=False)
            memory_succeeded = result is not None
        if not memory_succeeded:
            ok = await self.openai_messages.run_cache_heartbeat()
        else:
            ok = True
        if not ok:
            return False
        self._heartbeat_silent_count += 1
        if memory_succeeded:
            self._heartbeat_since_memory = 0
        else:
            self._heartbeat_since_memory += 1
        return True

    async def maybe_reset_expired_context(self, now: Optional[datetime] = None) -> bool:
        """下一条消息到来时，如果 OpenAI 上下文已超过预期 TTL 就滑动窗口并重置

        只在上下文从上次请求起一直安静（没有更新的消息进入上下文）时重置，避免把
        排队/未处理的新消息一起丢掉；已有后台心跳调度或请求在跑时跳过。滑动窗口的
        结果随后会被新 context 取代，但保留它符合「超过 TTL 后按旧策略清理一次再
        重置」的约定。
        """
        if self._heartbeat_scheduled:
            return False
        provider = await get_model_provider(self.session.session_id)
        if not uses_cache_heartbeat(provider):
            return False
        context = self.openai_messages.context
        if context.locked or self.openai_messages.fetcher_lock.locked():
            return False
        if self._pending_note_cycle_scheduled or self._pending_note_cycle_lock.locked():
            return False
        last_request = await context.last_request_time()
        if last_request is None:
            return False
        now = now or datetime.now()
        if (now - last_request).total_seconds() <= OPENAI_CACHE_TTL_SECONDS:
            return False
        last_message = context.last_llm_message_time()
        if last_message is not None and last_message > last_request:
            return False
        try:
            await context.run_sliding_window(OPENAI_CACHE_TTL_SECONDS)
        except Exception as e:
            logger.warning(f"[Heartbeat] 会话 {self.session.session_id} TTL 过期后的滑动窗口失败: {e}")
        try:
            await self.openai_messages.reset_context()
        except Exception as e:
            logger.exception(f"[Heartbeat] 会话 {self.session.session_id} TTL 过期后重置上下文失败: {e}")
            return False
        self._heartbeat_silent_count = 0
        self._heartbeat_since_memory = 0
        logger.info(f"[Heartbeat] 会话 {self.session.session_id} 缓存已超过 TTL，已滑动窗口并重置上下文")
        return True

    async def run_pending_note_cycle(
        self,
        push_result: bool = True,
        force_generate: bool = False,
    ) -> Optional[list[dict[str, Any]]]:
        """生成待定笔记（若有新消息）并立即跑一轮记忆整理

        Args:
            push_result: 整理结束后是否把结果事件推送到当前会话
            force_generate: 即使累计消息数为 0 也从最近缓存消息重新生成（手动 compact 用）

        Returns:
            本轮新增的笔记列表；没有可整理的待定笔记或请求失败时返回 None
        """
        async with self._pending_note_cycle_lock:
            try:
                if self.pending_note_message_count > 0 or force_generate:
                    # 先清零再分析：失败时等下一个触发点（夜间重置 / 新消息），不紧循环重试
                    self.pending_note_message_count = 0
                    await self.analyze_pending_notes()
                if not self.pending_notes:
                    return None
                event_text = await self._build_memory_round_event()
                self._memory_round_added_notes = []
                self._memory_round_active = True
                try:
                    success = await self.openai_messages.run_memory_round(event_text)
                finally:
                    self._memory_round_active = False
                if not success:
                    # 失败时保留待定笔记，下一次触发（夜间重置 / 新消息）会再整理
                    return None
                self.pending_notes.clear()
                added_notes = list(self._memory_round_added_notes)
                if push_result:
                    try:
                        await self.post_pending_note_result(added_notes)
                    except Exception as e:
                        logger.warning(f"[PendingNotes] 推送记忆整理结果失败: {e}")
                return added_notes
            except Exception as e:
                logger.exception(f"[PendingNotes:{self.session.session_id}] 记忆整理流程失败: {e}")
                return None

    async def analyze_pending_notes(self, chat_history: Optional[str] = None) -> None:
        """从聊天记录中提取待定笔记

        自动触发时机由 :meth:`is_pending_note_due` / :meth:`run_pending_note_cycle`
        控制（累计消息数 + 会话空闲接近滑动窗口，或每日重置前）；``chat_history``
        为 ``None`` 时回退到最近 50 条缓存消息。同一会话的分析串行执行，不会并发生成。
        """
        async with self._pending_note_lock:
            try:
                if chat_history is None:
                    chat_history = await self.session.get_cached_messages_string(
                        length=50,
                        include_self_message=True,
                        # 旧名字（今日计划）用于过滤改名之前已经落库的消息队列缓存
                        exclude_content_prefixes=("今日计划已更新", "今日背景意图已更新"),
                    )
                if not chat_history.strip():
                    return

                identity_text = await get_message_text("identity.md.jinja")

                note_manager = await get_context_notes(self.session.session_id)
                existing_notes = await note_manager.get_notes()
                existing_notes_text = ""
                if existing_notes:
                    existing_notes_text = "\n".join(
                        f"- [{n.id}] {n.content}{f' (关键词: {n.keywords})' if n.keywords else ''}"
                        for n in existing_notes[-20:]
                    )

                messages = [
                    await get_message_text(
                        "pending_note_generator.md.jinja",
                        identity=identity_text,
                        current_time=datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        existing_notes=existing_notes_text,
                    ),
                    generate_message(chat_history, "user"),
                ]

                response = await fetch_message(
                    [
                        generate_message(messages[0], "system"),
                        messages[1],
                    ],
                    reasoning_effort="medium",
                    identify="PendingNotes",
                )

                cleaned_response = re.sub(r"`{1,3}([a-zA-Z0-9]+)?", "", response).strip()
                note_list = json.loads(cleaned_response)

                if not isinstance(note_list, list):
                    logger.warning(f"[PendingNotes] LLM 返回格式异常: {type(note_list)}")
                    return

                new_count = 0
                for note_data in note_list:
                    if not isinstance(note_data, dict) or "content" not in note_data:
                        continue

                    content = note_data["content"].strip()
                    if not content:
                        continue

                    expire_hours = float(note_data.get("expire_hours", 72))
                    expire_hours = min(87600, max(0.5, expire_hours))

                    note_id = self._next_pending_note_id
                    self._next_pending_note_id += 1

                    self.pending_notes[note_id] = {
                        "content": content,
                        "keywords": note_data.get("keywords", ""),
                        "expire_hours": expire_hours,
                        "name": note_data.get("name", ""),
                        "created_time": datetime.now(),
                    }
                    new_count += 1

                if new_count > 0:
                    logger.info(f"[PendingNotes:{self.session.session_id}] 生成了 {new_count} 条待定笔记")

            except json.JSONDecodeError as e:
                logger.warning(f"[PendingNotes] LLM 返回非 JSON 格式: {e}")
            except Exception as e:
                logger.exception(f"[PendingNotes:{self.session.session_id}] 分析失败: {e}")

    async def analyze_pre_trigger_signals(self) -> PreTriggerSignals | None:
        """触发概率的预处理：由 Decisions API 依据最近的聊天记录判定五个布尔信号"""
        from ..utils.decision_judge import analyze_pre_trigger

        chat_history = await self.session.get_cached_messages_string(length=10, include_self_message=False)
        return await analyze_pre_trigger(chat_history, self.session.lang_str)

    @staticmethod
    def calculate_gate_probability(signals: PreTriggerSignals) -> float:
        probability = 0.5
        if signals.help_needed:
            probability += 1.0
        if signals.emotional_support_needed:
            probability += 0.2
        if signals.chatting_alone:
            probability += 0.15
        if signals.truncate:
            probability -= 2.0
        if signals.tech_topic:
            probability -= 0.1
        return max(0.0, min(1.0, probability))
