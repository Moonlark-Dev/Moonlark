#  Moonlark - A new ChatBot
#  Copyright (C) 2026  Moonlark Development Team
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as published
#  by the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.
# ##############################################################################

from typing import TYPE_CHECKING, Literal, Optional

from nonebot_plugin_openai.utils.message import generate_message, get_message, get_messages
from nonebot_plugin_openai.utils.functions import create_function_list
from nonebot_plugin_openai.utils.image_generation import generate_image
from nonebot_plugin_openai.utils.chat import fetch_message
from nonebot_plugin_alconna import UniMessage
from nonebot.log import logger
from ..config import config
from ..enums import MoodEnum
from ..lang import lang
from nonebot_plugin_openai.types import AsyncFunction, FunctionParameter, FunctionParameterWithEnum
from nonebot.adapters.onebot.v11 import Bot as OB11Bot
from nonebot_plugin_larkutils.jrrp import get_luck_value
from nonebot_plugin_bag.utils.item import get_bag_items
from nonebot_plugin_items.base.gift import GiftItem

from .tools import (
    browse_webpage,
    web_search,
    request_wolfram_alpha,
    search_abbreviation,
    describe_bilibili_video,
    resolve_b23_url,
    vm_create_task,
    vm_get_task_state,
    vm_send_input,
    vm_stop_task,
    is_vm_available,
    fetch_history_messages,
    get_weather,
    download_image,
    ImageDownloadError,
    draw_tarot_cards,
)
from ..utils.emoji import QQ_EMOJI_MAP
from .portrait import PORTRAIT_FILE_NAME, PORTRAIT_MIME_TYPE, get_moonlark_portrait
from .note_manager import (
    NOTE_TYPE_BASIC_INFO,
    NOTE_TYPE_USER,
    check_note,
    get_context_notes,
    normalize_note_type,
)
from .status_manager import get_status_manager

if TYPE_CHECKING:
    from ..core.processor import MessageProcessor


class ToolManager:
    def __init__(self, processor: Optional["MessageProcessor"] = None, lang_str: str = "zh_hans"):
        self.processor = processor
        self.lang_str = lang_str
        self.status_manager = get_status_manager()

    async def text(self, key: str, *args, **kwargs) -> str:
        if self.processor is not None:
            return await self.processor.session.text(key, *args, **kwargs)
        return await lang.text(key, self.lang_str, *args, **kwargs)

    async def browse_webpage(self, url: str) -> str:
        return await browse_webpage(url, self.text)

    async def web_search(self, keyword: str) -> str:
        return await web_search(keyword, self.text)

    async def get_weather(self, city: str) -> str:
        """获取指定城市的实时天气（和风天气）"""
        return await get_weather(city, self.text)

    async def search_abbreviation(self, text: str) -> str:
        return await search_abbreviation(text, self.text)

    async def describe_bilibili_video(self, bv_id: str, query: Optional[str] = None) -> str:
        return await describe_bilibili_video(bv_id, self.text, query)

    async def resolve_b23_url(self, b23_url: str) -> str:
        return await resolve_b23_url(b23_url, self.text)

    async def vm_create_task(self, command: str, title: str) -> str:
        return await vm_create_task(command, title, self.text)

    async def vm_get_task_state(self, task_id: str) -> str:
        return await vm_get_task_state(task_id, self.text)

    async def vm_send_input(self, task_id: str, input_text: str) -> str:
        return await vm_send_input(task_id, input_text, self.text)

    async def vm_stop_task(self, task_id: str) -> str:
        return await vm_stop_task(task_id, self.text)

    async def set_mood(self, mood: str, reason: Optional[str] = None, intensity: float = 0.5) -> None:
        try:
            mood_enum = MoodEnum(mood)
        except ValueError:
            return

        self.status_manager.set_mood(mood_enum, reason, intensity)

    async def draw_image(
        self,
        prompt: str,
        size: str = "auto",
        quality: str = "high",
        moonlark_portrait: bool = False,
    ) -> str:
        """根据提示词生成图片并发送到当前会话

        Args:
            prompt: 图片的文字描述
            size: 图片尺寸
            quality: 图片质量
            moonlark_portrait: 为 True 时将内置的 Moonlark 画像一并传给图像生成模型作为参考图

        Returns:
            工具执行结果
        """
        if self.processor is None:
            raise RuntimeError("processor is None")

        # 模型可能把布尔值写成字符串（如 "false"），字符串在 Python 中恒为真值，需显式转换
        if isinstance(moonlark_portrait, str):
            moonlark_portrait = moonlark_portrait.strip().lower() in {"true", "1", "yes"}

        reference_image = None
        if moonlark_portrait:
            reference_image = (
                PORTRAIT_FILE_NAME,
                await get_moonlark_portrait(),
                PORTRAIT_MIME_TYPE,
            )

        image_bytes = await generate_image(
            prompt,
            size=size,
            quality=quality,
            reference_image=reference_image,
        )

        message = UniMessage.image(raw=image_bytes)
        await message.send(target=self.processor.session.target, bot=self.processor.session.bot)

        return "图片已生成并发送"

    async def request_image(self, url: str) -> str:
        """下载指定 URL 的图片并加入当前对话，以便你直接查看图片内容

        Args:
            url: 图片的 URL 地址

        Returns:
            工具执行结果
        """
        if self.processor is None:
            raise RuntimeError("processor is None")
        if not self.processor.ENABLE_EMBEDDED_IMAGE:
            return "当前模型不支持图像，无法查看下载的图片"

        try:
            image, mime_type = await download_image(url)
        except ImageDownloadError as e:
            return f"图片获取失败：{e}"

        await self.processor.openai_messages.inject_image(
            image,
            mime_type,
            f"[图片] 这是你通过 request_image 加载的图片（来源：{url}），请查看其内容。",
        )
        return "图片已加入当前对话，你可以在接下来的回复中直接查看"

    async def draw_tarot(self, spread: str, question: str) -> str:
        """抽取塔罗牌并返回各个位置的牌与含义

        Args:
            spread: 牌型（single / three / celtic_cross）
            question: 提问者的问题，会原样出现在返回结果中

        Returns:
            各位置的牌名、正逆位与牌义
        """
        return await draw_tarot_cards(spread, question, self.text)

    async def calculate_luck_value(self, nickname: str) -> str:
        """计算用户的人品值

        Args:
            nickname: 用户的昵称

        Returns:
            人品值结果消息
        """
        if self.processor is None:
            raise RuntimeError("processor is None")
        users = await self.processor.session.get_users()
        if not (user_id := users.get(nickname)):
            return await self.text("tools_desc.calculate_luck_value.user_not_found", nickname)
        luck_value = await get_luck_value(user_id)
        return await self.text("tools_desc.calculate_luck_value.result", nickname, luck_value)

    async def query_gift(self, target_nickname: str) -> str:
        """查询用户背包中可赠送给 Moonlark 的礼物及其数量

        Args:
            target_nickname: 要查询的用户的昵称

        Returns:
            格式化的礼物列表
        """
        if self.processor is None:
            raise RuntimeError("processor is None")

        # 获取用户列表 {nickname: user_id}
        users = await self.processor.session.get_users()
        if not (user_id := users.get(target_nickname)):
            return f"找不到用户「{target_nickname}」"

        # 获取用户背包物品
        try:
            items = await get_bag_items(user_id)
        except Exception as e:
            return f"查询背包失败: {e}"

        # 过滤出 GiftItem 并按名称合并数量
        gift_counts = {}
        for item in items:
            if isinstance(item.stack.item, GiftItem):
                name = await item.stack.getName()
                gift_counts[name] = gift_counts.get(name, 0) + item.stack.count

        if not gift_counts:
            return f"用户「{target_nickname}」背包中没有可送给 Moonlark 的礼物"

        # 格式化输出
        lines = [f"{name}：{count}" for name, count in sorted(gift_counts.items(), key=lambda x: -x[1])]
        return "\n".join(lines)

    async def change_sleep_status(
        self, deal_type: Literal["ready", "delay"], delay_minutes: Optional[int] = None, reason: Optional[str] = None
    ) -> str:
        """修改睡觉状态，委托给session处理"""
        if self.processor is None:
            raise RuntimeError("processor is None")
        return await self.processor.session.change_sleep_status(
            deal_type=deal_type, delay_minutes=delay_minutes, reason=reason
        )

    async def apply_unlimited_tokens(self, reason: str, message_count: int) -> str:
        """申请额外的消息 Token，提交理由和最近聊天记录供审核。审核通过后在指定次数内不消耗 Token。

        Args:
            reason: 申请原因，必须说明为什么需要额外 Token
            message_count: 需要的额外消息数量（上限 10）
        """
        if self.processor is None:
            raise RuntimeError("processor is None")
        return await self.processor.apply_unlimited_tokens(reason=reason, message_count=message_count)

    async def select_tools(self, mode: Literal["group", "agent"]) -> list[AsyncFunction]:
        tools = []
        emoji_id_table = None
        processor = self.processor
        # 私聊会话也走 mode="group" 的工具列表（群聊工具一并注册），工具简介需要知道
        # 当前是不是私聊，才能渲染出与场景相符的文案。拿不到会话类型时按群聊处理。
        is_private = False
        if processor is not None:
            get_session_type = getattr(processor.session, "get_session_type", None)
            if get_session_type is not None:
                is_private = get_session_type() == "private"

        # === 通用工具 ===

        # browse_webpage
        tools.append(self.browse_webpage)

        # web_search
        tools.append(self.web_search)

        # get_weather (仅在配置了和风天气 API Key 时启用)
        if config.qweather_api_key:
            tools.append(self.get_weather)

        # request_wolfram_alpha
        tools.append(request_wolfram_alpha)

        # search_abbreviation
        tools.append(self.search_abbreviation)

        # describe_bilibili_video
        tools.append(self.describe_bilibili_video)

        # resolve_b23_url
        tools.append(self.resolve_b23_url)

        # VM tools (如果可用)
        if mode == "agent" and is_vm_available():
            # vm_create_task
            tools.append(self.vm_create_task)

            # vm_get_task_state
            tools.append(self.vm_get_task_state)

            # vm_send_input
            tools.append(self.vm_send_input)

            # vm_stop_task
            tools.append(self.vm_stop_task)

        # set_timer (群聊和私聊均可用)
        if processor:
            tools.append(processor.session.set_timer)

        # # === Group 模式特有工具 ===
        if processor and mode == "group":
            # 图片相关工具二选一：
            # - 主模型支持多模态：可以直接把 URL 图片拉进上下文（request_image）
            # - 否则模型看不到原图，只能依赖 VLM 生成的描述，需要 query_image 按需追问细节
            if processor.ENABLE_EMBEDDED_IMAGE:
                tools.append(self.request_image)
            else:
                tools.append(processor.query_image)
            tools.append(processor.send_message)

            # delete_message：说错话时撤回自己刚发的消息（并退还 Token）；
            # 群管理功能开启后也可撤回群成员的消息
            tools.append(processor.delete_message)

            # 群管理工具：仅在群管理功能开启且 Moonlark 是管理员时可用
            admin_enabled = False
            try:
                admin_enabled = await processor._is_admin_feature_enabled()
            except Exception as e:
                logger.debug(f"[Chat] 检查群管理功能开关失败: {e}")
            if admin_enabled:
                tools.append(self.mute_member)
                tools.append(self.unmute_member)

            # leave_for_a_while
            tools.append(processor.leave_for_a_while)

            # get_note_poster
            tools.append(self.push_note)

            # get_note_remover
            tools.append(self.remove_note)

            # apply_pending_note
            tools.append(self.apply_pending_note)

            # sticker tools
            tools.append(processor.sticker_tools.save_sticker)
            tools.append(processor.sticker_tools.send_sticker)

            # meme tools（外部梗图源，独立于表情包收藏体系）
            tools.append(processor.meme_tools.search_meme)
            tools.append(processor.meme_tools.send_meme)

            # ask_ai
            tools.append(processor.ai_agent.ask_ai)

            # refuse_interaction_request
            tools.append(self.deal_interaction_request)

            # draw_image
            tools.append(self.draw_image)

            # draw_tarot
            tools.append(self.draw_tarot)

            # calculate_luck_value
            tools.append(self.calculate_luck_value)

            # query_gift
            tools.append(self.query_gift)

            # apply_unlimited_tokens
            tools.append(self.apply_unlimited_tokens)

            # change_sleep_status
            tools.append(self.change_sleep_status)

            # query_history_message
            tools.append(self.query_history_message)

            # recall_global_events
            tools.append(self.recall_global_events)

            # Conditional tools
            if processor and processor.session.is_napcat_bot():
                tools.append(processor.poke)
            if processor and processor.session.__class__.__name__ == "GroupSession":
                emoji_id_table = "/".join([f"{emoji}({emoji_id})" for emoji_id, emoji in QQ_EMOJI_MAP.items()])
                tools.append(processor.send_reaction)
            else:
                emoji_id_table = None

        return await create_function_list(
            tools,
            emoji_table=emoji_id_table,
            is_private=is_private,
            is_group_session=not is_private,
        )

    async def mute_member(self, nickname: str, duration_minutes: int = 10) -> str:
        """禁言群成员（仅群管理功能开启时注册为可用工具）"""
        if self.processor is None:
            raise RuntimeError("processor is None")
        return await self.processor.mute_member(nickname, duration_minutes)

    async def unmute_member(self, nickname: str) -> str:
        """解除群成员禁言（仅群管理功能开启时注册为可用工具）"""
        if self.processor is None:
            raise RuntimeError("processor is None")
        return await self.processor.unmute_member(nickname)

    async def deal_interaction_request(self, interaction_id: str, deal_type: Literal["dodge", "bite", "enjoy"]) -> None:
        if self.processor is None:
            raise RuntimeError("processor is not set")
        if deal_type == "enjoy":
            await self.processor.accept_interaction_request(interaction_id)
        else:
            await self.processor.refuse_interaction_request(interaction_id, deal_type)

    async def remove_note(self, note_id: int) -> Optional[str]:
        # Get the note manager for this context

        if self.processor is None:
            raise RuntimeError("processor is None")
        note_manager = await get_context_notes(self.processor.session.session_id)
        # Try to delete the note
        success = await note_manager.delete_note(note_id)
        if not success:
            return await self.text("note.remove_not_found", note_id)

    async def _validate_note_subject(self, note_type: str, subject: str) -> Optional[str]:
        """校验中心词：必填；用户画像类笔记必须使用当前会话中的用户昵称"""
        if not subject:
            return await self.text("note.missing_subject")
        if note_type not in (NOTE_TYPE_USER, NOTE_TYPE_BASIC_INFO) or self.processor is None:
            return None
        try:
            users = await self.processor.session.get_users()
        except Exception:
            # 拿不到用户列表时不阻断笔记创建，交给 Check Note 的提示词约束
            return None
        if users and subject not in users:
            return await self.text("note.subject_not_user", subject)
        return None

    async def push_note(
        self, text: str, expire_hours: Optional[float] = None, keywords: Optional[str] = None
    ) -> Optional[str]:
        # Get the note manager for this context
        if self.processor is None:
            raise RuntimeError("Session is None")
        note_manager = await get_context_notes(self.processor.session.session_id)
        note_check_result = await check_note(self.processor.session, keywords, text, expire_hours)
        if not note_check_result["create"]:
            return await self.text("note.not_create", note_check_result["comment"])
        text = note_check_result["text"]
        keywords = note_check_result["keywords"]
        expire_hours = note_check_result["expire_hours"]
        note_type = normalize_note_type(note_check_result["type"])
        subject = (note_check_result["subject"] or "").strip()
        if error_text := await self._validate_note_subject(note_type, subject):
            return error_text
        note = await note_manager.create_note(
            content=text,
            keywords=keywords or "",
            expire_hours=expire_hours or 87600,
            note_type=note_type,
            subject=subject,
            private=bool(note_check_result["private"]),
        )
        record = getattr(self.processor, "record_memory_round_note", None)
        if callable(record):
            record(note)

    async def apply_pending_note(self, note_id: int) -> str:
        """应用一条待定笔记到永久存储

        Args:
            note_id: 待定笔记的 ID（如 #0, #1）

        Returns:
            操作结果消息
        """
        if self.processor is None:
            raise RuntimeError("processor is None")

        pending = self.processor.pending_notes.get(note_id)
        if pending is None:
            return await self.text("pending_note.not_found", note_id)

        # 待定笔记也必须经过 Check Note 审查后才能写入永久存储
        note_check_result = await check_note(
            self.processor.session,
            pending.get("keywords"),
            pending["content"],
            pending.get("expire_hours"),
        )
        if not note_check_result["create"]:
            return await self.text("note.not_create", note_check_result["comment"])
        content = note_check_result["text"]
        keywords = note_check_result["keywords"]
        expire_hours = note_check_result["expire_hours"]
        note_type = normalize_note_type(note_check_result["type"])
        subject = (note_check_result["subject"] or "").strip()
        if error_text := await self._validate_note_subject(note_type, subject):
            return error_text

        note_manager = await get_context_notes(self.processor.session.session_id)
        note = await note_manager.create_note(
            content=content,
            keywords=keywords or "",
            expire_hours=expire_hours or 87600,
            note_type=note_type,
            subject=subject,
            private=bool(note_check_result["private"]),
        )
        record = getattr(self.processor, "record_memory_round_note", None)
        if callable(record):
            record(note)
        self.processor.pending_notes.pop(note_id, None)

        return await self.text("pending_note.applied", note_id, content)

    async def recall_global_events(self) -> str:
        from ..core.session import groups

        result_parts = []

        current_session_id = self.processor.session.session_id

        # 收集其他会话的最近消息作为上下文
        other_sessions_text = []
        for session_id, session in groups.items():
            if session_id == current_session_id:
                continue
            session_name = await session.get_session_name()
            recent = await session.get_cached_messages_string(length=20, include_self_message=True)
            if recent:
                other_sessions_text.append(f"会话 {session_name}:\n{recent}")

        if other_sessions_text:
            combined = "\n\n---\n\n".join(other_sessions_text)
            try:
                messages = await get_messages(
                    "recall_global_events",
                    chat_history=combined,
                )
                summary = await fetch_message(
                    messages=messages,
                    identify="Recall Global Events",
                    reasoning_effort="low",
                )
                result_parts.append("其他会话的事件摘要:\n" + summary)
            except Exception as e:
                logger.warning(f"[ToolManager] 全局事件摘要失败: {e}")
                result_parts.append("其他会话中暂时没有值得注意的事件。")
        else:
            result_parts.append("其他会话中暂无消息。")

        return "\n\n".join(result_parts)

    async def query_history_message(self, query: str) -> str:
        if self.processor is None:
            raise RuntimeError("processor is None")

        # 拉取历史消息作为上下文
        context = await fetch_history_messages(group_id=self.processor.session.session_id)
        if not context:
            return "历史消息库为空，无法查询。"

        # 使用 get_messages 一次性加载 system 和 user prompt
        messages = await get_messages(
            "query_history",
            context=context,
            query=query,
        )
        return await fetch_message(messages=messages, identify="Query History Message")
