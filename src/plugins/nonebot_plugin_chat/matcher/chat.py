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

import json

from nonebot import on_command
from nonebot.log import logger
from nonebot.adapters import Bot, Event, Message
from nonebot.adapters.qq import Bot as QQBot
from nonebot.matcher import Matcher
from nonebot.params import CommandArg
from nonebot_plugin_alconna import Button, UniMessage
from nonebot_plugin_larkutils import get_group_id, get_user_id, is_superuser
from nonebot_plugin_larkutils.command import get_command_prefix
from nonebot_plugin_larkutils.user import private_message
from nonebot_plugin_orm import async_scoped_session

from nonebot_plugin_chat.core.session import (
    get_session_directly,
    group_disable,
    groups,
    reset_session,
    review_and_reset_all_sessions,
)
from nonebot_plugin_chat.core.session.base import BaseSession

from ..lang import lang
from ..models import ChatGroup, PrivateChatConfig
from ..utils.group_admin import (
    fetch_bot_group_role,
    get_group_id_from_event,
    is_admin_role,
    is_group_operator,
)
from ..utils.group_announcement import refresh_group_announcement_cache
from ..utils.provider import (
    DEFAULT_PROVIDER,
    VALID_PROVIDERS,
    ModelProvider,
    clear_session_model_provider,
    get_global_model_provider,
    get_model_provider,
    get_session_model_provider,
    is_default_provider,
    list_session_model_providers,
    normalize_provider,
    reset_global_model_provider,
    set_global_model_provider,
    set_session_model_provider,
)
from ..utils.proactive import (
    MORE_TIER_MIN_FAVORABILITY,
    PROACTIVE_TIERS,
    can_use_tier,
    get_cooldown_hours,
    normalize_tier,
)
from ..utils.setting import (
    GROUP_SETTINGS,
    PRIVATE_SETTINGS,
    SETTING_OPTIONS,
    build_cmd_input,
    build_setting_option_command,
    is_group_manager,
)
from ..utils.timing_stats import timing_stats_manager

PRIVATE_CHAT_COMMANDS = ("switch", "on", "off", "reset", "model", "stream", "proactive", "setting")
GROUP_ONLY_CHAT_COMMANDS = ("enhance", "admin", "announcement", "announce", "announcements", "notice")


def get_keyboard_row(button_count: int) -> int | None:
    """按钮过多时分两行排布，避免 QQ 官方截断标签；3 个及以下交给适配器默认处理。"""
    return (button_count + 1) // 2 if button_count > 3 else None


async def resolve_session_name(session_id: str) -> str:
    """用现有缓存解析会话名称，拿不到时返回空串

    只有仍然留在 ``groups`` 里的活跃会话才有缓存可用：私聊取会话建立时缓存的
    昵称；群聊走 ``get_session_name()``（QQ 官方群优先命中群信息缓存）。非活跃
    会话通常已经被重置或归档，没有现成的名称数据，这里不额外调用接口。
    """
    session = groups.get(session_id)
    if session is None:
        return ""
    try:
        if session.get_session_type() == "private":
            return getattr(session, "nickname", "") or ""
        return (await session.get_session_name()) or ""
    except Exception as e:
        logger.debug(f"获取会话 {session_id} 的名称失败: {e}")
        return ""


async def format_session_label(session_id: str) -> str:
    """会话展示标签：``qq_xxx（会话名称）``，拿不到名称时只显示会话 ID"""
    name = await resolve_session_name(session_id)
    if not name or name == session_id:
        return session_id
    return f"{session_id}（{name}）"


class CommandHandler:
    def __init__(
        self,
        mathcer: Matcher,
        bot: Bot,
        session: async_scoped_session,
        message: Message,
        event: Event,
        group_id: str,
        user_id: str,
    ):
        self.matcher = mathcer
        self.bot = bot
        self.session = session
        self.event = event
        self.group_id = group_id
        self.user_id = user_id
        self.argv = message.extract_plain_text().split(" ")
        self.is_private_chat = False
        self.group_config = ChatGroup(group_id=self.group_id, enabled=False)
        self.private_config: PrivateChatConfig | None = None

    async def setup(self) -> "CommandHandler":
        self.is_private_chat = await private_message(self.event)
        if self.is_private_chat:
            self.private_config = await self.session.get(PrivateChatConfig, {"user_id": self.user_id})
            return self
        self.group_config = (await self.session.get(ChatGroup, {"group_id": self.group_id})) or ChatGroup(
            group_id=self.group_id,
            enabled=False,
        )
        return self

    def is_group_enabled(self) -> bool:
        if self.is_private_chat:
            # 私聊 Chat 默认开启，未创建过配置的用户视为已启用
            return self.private_config.enabled if self.private_config is not None else True
        return self.group_config.enabled

    async def handle_switch(self) -> None:
        if self.is_group_enabled():
            await self.handle_off()
        else:
            await self.handle_on()

    async def get_setting_permission(self) -> bool:
        """当前用户能否调整会话设置：私聊始终可以，群聊仅管理员、群主或超级用户。"""
        if self.is_private_chat:
            return True
        if await is_group_manager(self.bot, self.event):
            return True
        try:
            return await is_superuser(self.event, self.bot)
        except Exception as e:
            logger.debug(f"获取超级用户状态失败，无法判断设置权限: {e}")
            return False

    async def require_setting_permission(self) -> None:
        if not await self.get_setting_permission():
            await lang.finish("command.setting.no_permission", self.user_id)

    async def get_permission_text(self, manageable: bool) -> str:
        if self.is_private_chat:
            key = "command.setting.permission_private"
        elif manageable:
            key = "command.setting.permission_admin"
        else:
            key = "command.setting.permission_member"
        return await lang.text(key, self.user_id)

    def get_setting_keys(self) -> tuple[str, ...]:
        return PRIVATE_SETTINGS if self.is_private_chat else GROUP_SETTINGS

    def get_proactive_tier(self) -> str:
        """当前用户的主动私聊档位，未配置或旧数据时回退默认档。"""
        return normalize_tier(getattr(self.private_config, "proactive_tier", None))

    def get_setting_value(self, key: str) -> str:
        if key == "switch":
            return "on" if self.is_group_enabled() else "off"
        if key == "mode":
            # 新建但尚未落库的 ChatGroup 不会带上列默认值，这里回退到默认模式
            return self.group_config.interaction_mode or "standard"
        if key == "enhance":
            return "on" if self.group_config.enhance else "off"
        if key == "stream":
            enabled = self.private_config is not None and bool(self.private_config.stream)
            return "on" if enabled else "off"
        if key == "gal_mode":
            enabled = self.private_config is not None and bool(self.private_config.gal_mode)
            return "on" if enabled else "off"
        if key == "proactive":
            return self.get_proactive_tier()
        raise KeyError(key)

    async def get_setting_option_show(self, key: str, option: str) -> str:
        if key == "mode":
            name = await lang.text(f"command.mode.name.{option}", self.user_id)
        elif key == "proactive":
            name = await lang.text(f"command.proactive.tier.{option}", self.user_id)
        else:
            name = await lang.text(f"command.setting.option_{option}", self.user_id)
        return f"{option}（{name}）"

    async def merge_group_config(self) -> None:
        await self.session.merge(self.group_config)
        await self.session.commit()

    async def handle_off(self) -> None:
        if self.is_private_chat:
            await self.handle_private_switch(False)
            return
        await self.require_setting_permission()
        self.group_config.enabled = False
        await self.merge_group_config()
        await group_disable(self.group_id)
        await lang.finish("command.switch.disabled", self.user_id)

    async def handle_on(self) -> None:
        if self.is_private_chat:
            await self.handle_private_switch(True)
            return
        await self.require_setting_permission()
        self.group_config.enabled = True
        await self.merge_group_config()
        await lang.finish("command.switch.enabled", self.user_id)

    async def handle_private_switch(self, enabled: bool) -> None:
        if self.private_config is None:
            self.private_config = PrivateChatConfig(user_id=self.user_id, enabled=enabled)
        else:
            self.private_config.enabled = enabled
        await self.session.merge(self.private_config)
        await self.session.commit()
        key = "command.switch_private.enabled" if enabled else "command.switch_private.disabled"
        await lang.finish(key, self.user_id)

    async def handle_desire(self) -> None:
        session = await self.get_group_session()
        details = await session.get_probability_details()
        await lang.send(
            "command.desire.get",
            self.user_id,
            round(details["final_probability"] * 100, 2),  # 消息触发概率 (%)
            details["accumulated_length"],  # 当前累计文本长度
            round(details["base_probability"] * 100, 2),  # 基础触发概率 (%)
            details["ghot_coefficient"],  # 群热度分数系数
            round(details["interest_coefficient"], 2),  # 兴趣系数
        )

    async def handle_mute(self) -> None:
        session = await self.get_group_session()
        await session.mute()
        await lang.finish("command.mute", self.user_id)

    async def handle_unmute(self) -> None:
        session = await self.get_group_session()
        session.mute_until = None
        await lang.finish("command.unmute", self.user_id)

    async def handle_calls(self) -> None:
        session = await self.get_group_session()
        await self.matcher.finish("\n".join(session.tool_calls_history))

    async def handle_reset(self) -> None:
        """重置会话：不带参数时重置当前会话，指定会话 ID 时仅超级用户可用

        用户主动重置会同时遗忘该会话已生成的事件摘要，否则新上下文的元数据仍会注入
        重置前的「此前的事件」，模型看起来还记得原来的对话。
        """
        target_session_id = self.argv[1] if len(self.argv) > 1 else ""
        if not target_session_id:
            result = await reset_session(self.group_id, forget_events=True)
            if result:
                await lang.finish("command.reset.success", self.user_id)
            else:
                await lang.finish("command.reset.not_found", self.user_id)

        # 重置其他会话属于管理操作，仅超级用户可用
        if not await is_superuser(self.event, self.bot):
            await lang.finish("command.reset.no_permission", self.user_id)

        if await reset_session(target_session_id, forget_events=True):
            await lang.finish("command.reset.session_success", self.user_id, target_session_id)
        else:
            await lang.finish("command.reset.session_not_found", self.user_id, target_session_id)

    async def handle_stop(self) -> None:
        session = await self.get_group_session()
        await session.processor.openai_messages.stop_fetcher()
        await lang.finish("command.stop", self.user_id)

    async def handle_stats(self) -> None:
        """处理统计命令"""
        # 获取当前会话的统计
        session_stats = timing_stats_manager.get_session_stats(self.group_id)
        # 获取全局统计
        global_stats = timing_stats_manager.get_global_stats()

        # 构建统计信息
        session_fetch = (
            f"{session_stats.avg_fetch_time_ms:.2f}ms" if session_stats and session_stats.avg_fetch_time_ms else "N/A"
        )
        session_fetch_count = session_stats.fetch_count if session_stats else 0
        session_reply = (
            f"{session_stats.avg_reply_time_ms:.2f}ms" if session_stats and session_stats.avg_reply_time_ms else "N/A"
        )
        session_reply_count = session_stats.reply_count if session_stats else 0

        global_fetch = f"{global_stats.avg_fetch_time_ms:.2f}ms" if global_stats.avg_fetch_time_ms else "N/A"
        global_fetch_count = global_stats.fetch_count
        global_reply = f"{global_stats.avg_reply_time_ms:.2f}ms" if global_stats.avg_reply_time_ms else "N/A"
        global_reply_count = global_stats.reply_count

        await lang.finish(
            "command.stats.result",
            self.user_id,
            session_fetch,
            session_fetch_count,
            session_reply,
            session_reply_count,
            global_fetch,
            global_fetch_count,
            global_reply,
            global_reply_count,
        )

    async def handle_block(self) -> None:
        if len(self.argv) < 2:
            await lang.finish("command.no_argv", self.user_id)

        target_type = self.argv[1]

        if target_type == "user":
            if len(self.argv) < 3:
                await lang.finish("command.no_argv", self.user_id)
            action = self.argv[2]
            blocked_list = json.loads(self.group_config.blocked_user)

            if action == "list":
                await lang.finish("command.block.user.list", self.user_id, ", ".join(blocked_list))

            if len(self.argv) < 4:
                await lang.finish("command.no_argv", self.user_id)
            target_id = self.argv[3]

            if action == "add":
                if target_id not in blocked_list:
                    blocked_list.append(target_id)
                    self.group_config.blocked_user = json.dumps(blocked_list)
                    await self.merge_group_config()
                    await lang.finish("command.block.user.added", self.user_id, target_id)
                else:
                    await lang.finish("command.block.user.exists", self.user_id, target_id)
            elif action == "remove":
                if target_id in blocked_list:
                    blocked_list.remove(target_id)
                    self.group_config.blocked_user = json.dumps(blocked_list)
                    await self.merge_group_config()
                    await lang.finish("command.block.user.removed", self.user_id, target_id)
                else:
                    await lang.finish("command.block.user.not_found", self.user_id, target_id)

        elif target_type == "keyword":
            if len(self.argv) < 3:
                await lang.finish("command.no_argv", self.user_id)
            action = self.argv[2]
            blocked_list = json.loads(self.group_config.blocked_keyword)

            if action == "list":
                await lang.finish("command.block.keyword.list", self.user_id, ", ".join(blocked_list))

            if len(self.argv) < 4:
                await lang.finish("command.no_argv", self.user_id)
            target_keyword = self.argv[3]

            if action == "add":
                if target_keyword not in blocked_list:
                    blocked_list.append(target_keyword)
                    self.group_config.blocked_keyword = json.dumps(blocked_list)
                    await self.merge_group_config()
                    await lang.finish("command.block.keyword.added", self.user_id, target_keyword)
                else:
                    await lang.finish("command.block.keyword.exists", self.user_id, target_keyword)
            elif action == "remove":
                if target_keyword in blocked_list:
                    blocked_list.remove(target_keyword)
                    self.group_config.blocked_keyword = json.dumps(blocked_list)
                    await self.merge_group_config()
                    await lang.finish("command.block.keyword.removed", self.user_id, target_keyword)
                else:
                    await lang.finish("command.block.keyword.not_found", self.user_id, target_keyword)
        else:
            await lang.finish("command.no_argv", self.user_id)

    async def handle_ignore_mention(self) -> None:
        if len(self.argv) < 2:
            await lang.finish("command.no_argv", self.user_id)

        action = self.argv[1]
        ignore_list = json.loads(self.group_config.ignore_mention_user)

        if action == "list":
            await lang.finish("command.ignore_mention.list", self.user_id, ", ".join(ignore_list))

        if len(self.argv) < 3:
            await lang.finish("command.no_argv", self.user_id)
        target_id = self.argv[2]

        if action == "add":
            if target_id not in ignore_list:
                ignore_list.append(target_id)
                self.group_config.ignore_mention_user = json.dumps(ignore_list)
                await self.merge_group_config()
                await lang.finish("command.ignore_mention.added", self.user_id, target_id)
            else:
                await lang.finish("command.ignore_mention.exists", self.user_id, target_id)
        elif action == "remove":
            if target_id in ignore_list:
                ignore_list.remove(target_id)
                self.group_config.ignore_mention_user = json.dumps(ignore_list)
                await self.merge_group_config()
                await lang.finish("command.ignore_mention.removed", self.user_id, target_id)
            else:
                await lang.finish("command.ignore_mention.not_found", self.user_id, target_id)

    async def _warn_if_gemini_unavailable(self, provider: ModelProvider) -> None:
        if provider != "gemini":
            return
        from nonebot_plugin_gemini.config import config as gemini_config

        if not gemini_config.gemini_api_key:
            logger.warning("已切换为 gemini，但未配置 GEMINI_API_KEY，Chat 请求会失败")

    async def show_model_rules(self) -> None:
        """展示 ``/chat model`` 的用法与当前 Provider 规则（仅超级用户可用）"""
        global_provider = await get_global_model_provider()
        current_provider = await get_model_provider(self.group_id)
        current_is_custom = await get_session_model_provider(self.group_id) is not None
        source_key = "command.model.source.session" if current_is_custom else "command.model.source.global"
        lines = [
            await lang.text("command.model.rules", self.user_id),
            "",
            await lang.text("command.model.global", self.user_id, global_provider),
            await lang.text(
                "command.model.current",
                self.user_id,
                await format_session_label(self.group_id),
                current_provider,
                await lang.text(source_key, self.user_id),
            ),
        ]
        providers = await list_session_model_providers()
        lines.append("")
        if providers:
            lines.append(await lang.text("command.model.sessions", self.user_id))
            for session_id, provider in providers.items():
                session_line = await lang.text(
                    "command.model.session_line",
                    self.user_id,
                    await format_session_label(session_id),
                    provider,
                )
                lines.append(session_line)
        else:
            lines.append(await lang.text("command.model.no_sessions", self.user_id))
        await self.matcher.finish("\n".join(lines))

    async def handle_model(self) -> None:
        """查看规则或设置模型 Provider（全局默认 / 指定会话，仅超级用户可用）"""
        if not await is_superuser(self.event, self.bot):
            await lang.finish("command.model.no_permission", self.user_id)

        if len(self.argv) < 2:
            await self.show_model_rules()
            return

        arguments = [argument for argument in self.argv[1:] if argument.strip()]
        raw_provider = arguments[0] if arguments else ""
        target_session_id = arguments[1] if len(arguments) > 1 else ""

        if is_default_provider(raw_provider):
            if target_session_id:
                global_provider = await get_global_model_provider()
                if await clear_session_model_provider(target_session_id):
                    logger.info(f"会话 {target_session_id} 的模型 Provider 已恢复为跟随全局（操作者 {self.user_id}）")
                    await lang.finish(
                        "command.model.session_reset",
                        self.user_id,
                        target_session_id,
                        global_provider,
                    )
                await lang.finish("command.model.session_default_unchanged", self.user_id, target_session_id)
            await reset_global_model_provider()
            logger.info(f"全局模型 Provider 已恢复默认 {DEFAULT_PROVIDER}（操作者 {self.user_id}）")
            await lang.finish("command.model.reset", self.user_id, DEFAULT_PROVIDER)

        provider = normalize_provider(raw_provider)
        if provider is None:
            await lang.finish(
                "command.model.invalid",
                self.user_id,
                raw_provider,
                "|".join((*VALID_PROVIDERS, "default")),
            )

        if target_session_id:
            if await get_session_model_provider(target_session_id) == provider:
                await lang.finish("command.model.session_unchanged", self.user_id, target_session_id, provider)
            await set_session_model_provider(target_session_id, provider)
            logger.info(f"会话 {target_session_id} 的模型 Provider 已切换为 {provider}（操作者 {self.user_id}）")
            await self._warn_if_gemini_unavailable(provider)
            await lang.finish("command.model.session_changed", self.user_id, target_session_id, provider)

        if await get_global_model_provider() == provider:
            await lang.finish("command.model.unchanged", self.user_id, provider)
        await set_global_model_provider(provider)
        logger.info(f"全局模型 Provider 已切换为 {provider}（操作者 {self.user_id}）")
        await self._warn_if_gemini_unavailable(provider)
        await lang.finish("command.model.changed", self.user_id, provider)

    async def handle_mode(self) -> None:
        """处理互动模式切换命令"""
        if len(self.argv) < 2:
            await lang.finish(
                "command.mode.current",
                self.user_id,
                await lang.text(f"command.mode.name.{self.group_config.interaction_mode}", self.user_id),
            )
        mode = self.argv[1]
        if mode not in ("passionate", "standard", "silent"):
            await lang.finish("command.no_argv", self.user_id)
        await self.require_setting_permission()
        mode_name = await lang.text(f"command.mode.name.{mode}", self.user_id)
        if mode == self.group_config.interaction_mode:
            await lang.finish("command.mode.unchanged", self.user_id, mode_name)
        self.group_config.interaction_mode = mode
        await self.merge_group_config()
        await reset_session(self.group_id)
        await lang.finish("command.mode.changed", self.user_id, mode_name)

    async def handle_stream(self) -> None:
        """处理私聊流式发送开关：不带参数时展示当前状态，用户只能设置自己的"""
        if not self.is_private_chat:
            await lang.finish("command.stream.private_only", self.user_id)
        action = self.argv[1].strip().lower() if len(self.argv) > 1 else ""
        if action not in ("on", "off"):
            # 实验性功能，没有配置记录时按默认关闭处理
            enabled = self.private_config.stream if self.private_config is not None else False
            key = "command.stream.current_on" if enabled else "command.stream.current_off"
            await lang.finish(key, self.user_id)

        enabled = action == "on"
        config = self.private_config
        if config is None:
            # 私聊 Chat 默认开启；流式发送是实验性功能，按用户这次选择写入
            config = PrivateChatConfig(user_id=self.user_id, enabled=True, stream=enabled)
        else:
            config.stream = enabled
        self.private_config = config
        await self.session.merge(config)
        await self.session.commit()
        logger.info(f"用户 {self.user_id} 的私聊流式发送已{'开启' if enabled else '关闭'}")
        await lang.finish("command.stream.enabled" if enabled else "command.stream.disabled", self.user_id)

    async def _require_group_operator(self) -> None:
        """群管理相关指令只允许群主或管理员在群聊中使用"""
        raw_group_id = get_group_id_from_event(self.event, self.bot, self.group_id)
        if not await is_group_operator(self.event, self.bot, raw_group_id):
            await lang.finish("command.admin.no_permission", self.user_id)

    async def _refresh_active_meta(self) -> None:
        """群公告缓存变化后刷新当前活跃会话的 meta 消息"""
        session = groups.get(self.group_id)
        if session is None:
            return
        try:
            await session.processor.openai_messages.context.refresh_meta()
        except Exception as e:
            logger.warning(f"刷新会话 {self.group_id} 的 meta 消息失败: {e}")

    async def handle_admin(self) -> None:
        """群管理开关：chat admin on|off（仅群主/管理员，按会话隔离）"""
        if self.is_private_chat:
            await lang.finish("command.admin.group_only", self.user_id)
        action = self.argv[1].strip().lower() if len(self.argv) > 1 else ""
        if action not in ("", "on", "off"):
            await lang.finish("command.no_argv", self.user_id)
        await self._require_group_operator()
        raw_group_id = get_group_id_from_event(self.event, self.bot, self.group_id)
        role = await fetch_bot_group_role(self.bot, raw_group_id)
        if role is None:
            # 兼容无法即时查询机器人角色的场景：沿用数据库里最近一次的状态
            is_bot_admin = bool(self.group_config.is_admin)
        else:
            is_bot_admin = is_admin_role(role)
        self.group_config.is_admin = is_bot_admin
        if not is_bot_admin:
            # Moonlark 不是群管理员时自动关闭群管理功能
            self.group_config.admin_enabled = False
            await self.merge_group_config()
            if action == "on":
                await lang.finish("command.admin.not_admin", self.user_id)
            if action == "off":
                await lang.finish("command.admin.disabled", self.user_id)
            await lang.finish("command.admin.current_off", self.user_id)
        if action == "on":
            self.group_config.admin_enabled = True
            await self.merge_group_config()
            logger.info(f"群 {self.group_id} 的群管理功能已开启（操作者 {self.user_id}）")
            await lang.finish("command.admin.enabled", self.user_id)
        if action == "off":
            self.group_config.admin_enabled = False
            await self.merge_group_config()
            logger.info(f"群 {self.group_id} 的群管理功能已关闭（操作者 {self.user_id}）")
            await lang.finish("command.admin.disabled", self.user_id)
        key = "command.admin.current_on" if self.group_config.admin_enabled else "command.admin.current_off"
        await lang.finish(key, self.user_id)

    async def handle_announcement(self) -> None:
        """群公告缓存：chat announcement on|off|refresh（仅群主/管理员）"""
        if self.is_private_chat:
            await lang.finish("command.announcement.group_only", self.user_id)
        action = self.argv[1].strip().lower() if len(self.argv) > 1 else ""
        if action not in ("", "on", "off", "refresh"):
            await lang.finish("command.no_argv", self.user_id)
        await self._require_group_operator()
        if action == "":
            key = (
                "command.announcement.current_on"
                if self.group_config.announcement_enabled
                else "command.announcement.current_off"
            )
            await lang.finish(key, self.user_id)
        if action == "off":
            self.group_config.announcement_enabled = False
            await self.merge_group_config()
            await self._refresh_active_meta()
            logger.info(f"群 {self.group_id} 的群公告缓存已关闭（操作者 {self.user_id}）")
            await lang.finish("command.announcement.disabled", self.user_id)
        raw_group_id = get_group_id_from_event(self.event, self.bot, self.group_id)
        if action == "on":
            self.group_config.announcement_enabled = True
            await self.merge_group_config()
        try:
            summary = await refresh_group_announcement_cache(self.group_id, self.bot, raw_group_id)
        except Exception as e:
            logger.warning(f"群 {self.group_id} 刷新群公告缓存失败: {e}")
            if action == "on":
                await self._refresh_active_meta()
            await lang.finish("command.announcement.refresh_failed", self.user_id, str(e))
        if self.group_config.announcement_enabled:
            await self._refresh_active_meta()
        if action == "on":
            logger.info(f"群 {self.group_id} 的群公告缓存已开启（操作者 {self.user_id}）")
            key = "command.announcement.enabled" if summary else "command.announcement.enabled_empty"
            await lang.finish(key, self.user_id)
        logger.info(f"群 {self.group_id} 的群公告缓存已刷新（操作者 {self.user_id}）")
        key = "command.announcement.refreshed" if summary else "command.announcement.refreshed_empty"
        await lang.finish(key, self.user_id)

    async def handle_proactive(self) -> None:
        """查看权限并设置主动私聊档位：只能在私聊中使用，用户只能设置自己的档位"""
        if not self.is_private_chat:
            await lang.finish("command.proactive.private_only", self.user_id)

        from nonebot_plugin_larkuser.utils.user import get_user

        action = self.argv[1].strip().lower() if len(self.argv) > 1 else ""
        user = await get_user(self.user_id)
        favorability = user.get_fav()
        current_tier = self.get_proactive_tier()
        if not action:
            cooldown_hours = get_cooldown_hours(favorability, current_tier)
            cooldown_text = (
                await lang.text("command.proactive.cooldown_infinite", self.user_id)
                if cooldown_hours == float("inf")
                else await lang.text("command.proactive.cooldown_hours", self.user_id, f"{cooldown_hours:g}")
            )
            can_more = can_use_tier("more", favorability)
            more_text = (
                await lang.text("command.proactive.more_allowed", self.user_id)
                if can_more
                else await lang.text(
                    "command.proactive.more_denied",
                    self.user_id,
                    round(MORE_TIER_MIN_FAVORABILITY * 1000),
                )
            )
            lines = [
                await lang.text(
                    "command.proactive.current",
                    self.user_id,
                    current_tier,
                    await lang.text(f"command.proactive.tier.{current_tier}", self.user_id),
                ),
                await lang.text("command.proactive.cooldown", self.user_id, cooldown_text),
                more_text,
                await lang.text("command.proactive.usage", self.user_id),
            ]
            await self.matcher.finish("\n".join(lines))

        if action not in PROACTIVE_TIERS:
            await lang.finish("command.proactive.invalid", self.user_id, action, "|".join(PROACTIVE_TIERS))
        if not can_use_tier(action, favorability):
            await lang.finish(
                "command.proactive.more_denied",
                self.user_id,
                round(MORE_TIER_MIN_FAVORABILITY * 1000),
            )
        if action == current_tier:
            await lang.finish(
                "command.proactive.unchanged",
                self.user_id,
                action,
                await lang.text(f"command.proactive.tier.{action}", self.user_id),
            )

        config = self.private_config
        if config is None:
            # 私聊 Chat 默认开启；没有配置记录时新建一条保存档位
            config = PrivateChatConfig(user_id=self.user_id, enabled=True, proactive_tier=action)
        else:
            config.proactive_tier = action
        self.private_config = config
        await self.session.merge(config)
        await self.session.commit()
        logger.info(f"用户 {self.user_id} 的主动私聊档位已设置为 {action}")
        await lang.finish(
            "command.proactive.changed",
            self.user_id,
            action,
            await lang.text(f"command.proactive.tier.{action}", self.user_id),
        )

    async def handle_enhance(self) -> None:
        """处理群聊回复增强开关：不带参数时展示当前状态"""
        if self.is_private_chat:
            await lang.finish("command.enhance.group_only", self.user_id)
        action = self.argv[1].strip().lower() if len(self.argv) > 1 else ""
        if action not in ("on", "off"):
            key = "command.enhance.current_on" if self.group_config.enhance else "command.enhance.current_off"
            await lang.finish(key, self.user_id)
        await self.require_setting_permission()
        enabled = action == "on"
        self.group_config.enhance = enabled
        await self.merge_group_config()
        logger.info(f"群聊 {self.group_id} 的回复增强已{'开启' if enabled else '关闭'}（操作者 {self.user_id}）")
        provider = await get_model_provider(self.group_id)
        if enabled and provider != "openai":
            await lang.finish("command.enhance.enabled_provider_warning", self.user_id, provider)
        await lang.finish("command.enhance.enabled" if enabled else "command.enhance.disabled", self.user_id)

    async def send_qq_markdown(self, markdown: str, buttons: list[Button] | None = None) -> None:
        message = UniMessage().style(markdown, "markdown")
        if buttons:
            message = message.keyboard(*buttons, row=get_keyboard_row(len(buttons)))
        await message.send(target=self.event, bot=self.bot)

    async def handle_overview(self) -> None:
        """直接发送 chat 时展示开关状态、权限检查结果与常用用法的按钮。"""
        manageable = await self.get_setting_permission()
        status = await lang.text(
            "command.overview.status_on" if self.is_group_enabled() else "command.overview.status_off",
            self.user_id,
        )
        permission = await lang.text(
            "command.setting.permission_label",
            self.user_id,
            await self.get_permission_text(manageable),
        )
        if isinstance(self.bot, QQBot):
            markdown = "\n\n".join(
                [
                    await lang.text("command.overview.title_md", self.user_id),
                    await lang.text("command.overview.status", self.user_id, status),
                    permission,
                    await lang.text("command.overview.footer_md", self.user_id),
                ],
            )
            await self.send_qq_markdown(markdown, await self.build_overview_buttons())
            await self.matcher.finish()
            return
        text = "\n".join(
            [
                await lang.text("command.overview.title", self.user_id),
                await lang.text("command.overview.status", self.user_id, status),
                permission,
                await lang.text("command.overview.footer", self.user_id),
            ],
        )
        await self.matcher.finish(text)

    async def build_overview_buttons(self) -> list[Button]:
        prefix = get_command_prefix()
        buttons = [
            Button(
                "enter",
                await lang.text("command.overview.button_setting", self.user_id),
                text=f"{prefix}chat setting",
            ),
            Button(
                "enter",
                await lang.text("command.overview.button_switch", self.user_id),
                text=f"{prefix}chat switch",
            ),
        ]
        if not self.is_private_chat:
            buttons.append(
                Button(
                    "enter",
                    await lang.text("command.overview.button_mode", self.user_id),
                    text=f"{prefix}chat setting mode",
                ),
            )
        buttons.extend(
            [
                Button(
                    "enter",
                    await lang.text("command.overview.button_reset", self.user_id),
                    text=f"{prefix}chat reset",
                ),
                Button(
                    "enter",
                    await lang.text("command.overview.button_help", self.user_id),
                    text=f"{prefix}help chat",
                ),
            ],
        )
        return buttons

    async def build_settings_markdown(self, keys: tuple[str, ...], manageable: bool) -> str:
        permission = await lang.text(
            "command.setting.permission_label",
            self.user_id,
            await self.get_permission_text(manageable),
        )
        lines = [await lang.text("command.setting.title_md", self.user_id, permission), ""]
        for key in keys:
            label = await lang.text(f"command.setting.{key}", self.user_id)
            value = self.get_setting_value(key)
            content = build_cmd_input(f"{get_command_prefix()}chat setting {key}", value) if manageable else value
            lines.append(await lang.text("command.setting.item_md", self.user_id, label, content))
        if manageable:
            lines.extend(["", await lang.text("command.setting.footer_md", self.user_id)])
        return "\n".join(lines)

    async def build_settings_text(self, keys: tuple[str, ...], manageable: bool) -> str:
        lines = [
            await lang.text("command.setting.title", self.user_id),
            await lang.text(
                "command.setting.permission_label",
                self.user_id,
                await self.get_permission_text(manageable),
            ),
        ]
        for key in keys:
            label = await lang.text(f"command.setting.{key}", self.user_id)
            lines.append(await lang.text("command.setting.item", self.user_id, label, self.get_setting_value(key)))
        if manageable:
            lines.append(await lang.text("command.setting.footer", self.user_id))
        return "\n".join(lines)

    async def build_setting_detail_markdown(self, key: str, label: str, current: str) -> str:
        lines = [
            await lang.text("command.setting.detail.title_md", self.user_id, label, current),
            "",
            await lang.text("command.setting.detail.hint_md", self.user_id),
        ]
        for option in SETTING_OPTIONS[key]:
            show = await self.get_setting_option_show(key, option)
            if option == current:
                show += await lang.text("command.setting.detail.current_mark", self.user_id)
            command = f"{get_command_prefix()}{build_setting_option_command(key, option)}"
            lines.append(
                await lang.text("command.setting.detail.option_md", self.user_id, build_cmd_input(command, show)),
            )
        lines.extend(["", await lang.text("command.setting.detail.back_md", self.user_id)])
        return "\n".join(lines)

    async def build_setting_detail_text(self, key: str, label: str, current: str) -> str:
        lines = [
            await lang.text("command.setting.detail.title", self.user_id, label),
            await lang.text("command.setting.detail.current", self.user_id, current),
            await lang.text("command.setting.detail.hint", self.user_id),
        ]
        for option in SETTING_OPTIONS[key]:
            show = await self.get_setting_option_show(key, option)
            if option == current:
                show += await lang.text("command.setting.detail.current_mark", self.user_id)
            command = f"{get_command_prefix()}{build_setting_option_command(key, option)}"
            lines.append(await lang.text("command.setting.detail.option", self.user_id, show, command))
        lines.append(await lang.text("command.setting.detail.back", self.user_id))
        return "\n".join(lines)

    async def handle_setting(self) -> None:
        """查看当前会话的设置列表，或进入某一项的选择向导。"""
        keys = self.get_setting_keys()
        if len(self.argv) > 1 and self.argv[1].strip():
            await self.handle_setting_detail(self.argv[1].strip(), keys)
            return
        manageable = await self.get_setting_permission()
        if isinstance(self.bot, QQBot):
            markdown = await self.build_settings_markdown(keys, manageable)
            await self.send_qq_markdown(markdown)
            await self.matcher.finish()
            return
        await self.matcher.finish(await self.build_settings_text(keys, manageable))

    async def handle_setting_detail(self, key: str, keys: tuple[str, ...]) -> None:
        if key not in keys:
            await lang.finish("command.setting.invalid", self.user_id, key, "、".join(keys))
        await self.require_setting_permission()
        label = await lang.text(f"command.setting.{key}", self.user_id)
        current = self.get_setting_value(key)
        if isinstance(self.bot, QQBot):
            markdown = await self.build_setting_detail_markdown(key, label, current)
            await self.send_qq_markdown(markdown)
            await self.matcher.finish()
            return
        await self.matcher.finish(await self.build_setting_detail_text(key, label, current))

    async def handle_compact(self) -> None:
        """处理 compact 命令：分析待定笔记并重置消息队列"""
        from nonebot_plugin_larkutils.config import config as lark_config

        # 验证 superuser
        if self.user_id not in lark_config.superusers:
            await lang.finish("command.compact.no_permission", self.user_id)

        # 解析可选的会话 ID
        target_session_id = self.argv[1] if len(self.argv) > 1 else self.group_id

        # 获取目标会话
        if target_session_id not in groups:
            await lang.finish("command.compact.not_found", self.user_id, target_session_id)

        session = groups[target_session_id]

        # 如果还有新消息或待定笔记，先执行一次「生成待定笔记 + 记忆整理」轮次
        pending_result = None
        if session.cached_messages:
            pending_result = await session.processor.run_pending_note_cycle(push_result=False, force_generate=True)
            await lang.send("command.compact.pending_notes_analyzed", self.user_id)

        # 重置上下文（保存现有记录并换用新的 context index）
        await session.processor.openai_messages.reset_context()

        # 整理结果作为事件推送到重置后的上下文（trigger mode 为 none）
        if pending_result is not None:
            await session.processor.post_pending_note_result(pending_result)

        await lang.finish("command.compact.success", self.user_id, target_session_id)

    async def handle_review_all(self) -> None:
        """对所有会话执行记忆整理并重置消息队列，仅超级用户可用"""
        if not await is_superuser(self.event, self.bot):
            await lang.finish("command.review_all.no_permission", self.user_id)

        await lang.send("command.review_all.started", self.user_id)
        reviewed, deleted, reset = await review_and_reset_all_sessions(source="ManualReviewAll")
        await lang.finish("command.review_all.success", self.user_id, reviewed, deleted, reset)

    async def handle(self) -> None:
        if not self.argv or not self.argv[0]:
            await self.handle_overview()
            return
        if (
            self.is_private_chat
            and self.argv[0] not in PRIVATE_CHAT_COMMANDS
            and self.argv[0] not in GROUP_ONLY_CHAT_COMMANDS
        ):
            await lang.finish("command.private_only_switch", self.user_id)
        match self.argv[0]:
            case "switch":
                await self.handle_switch()
            case "desire":
                await self.handle_desire()
            case "mute":
                await self.handle_mute()
            case "unmute":
                await self.handle_unmute()
            case "calls":
                await self.handle_calls()
            case "on":
                await self.handle_on()
            case "off":
                await self.handle_off()
            case "block":
                await self.handle_block()
            case "ignore-mention":
                await self.handle_ignore_mention()
            case "reset":
                await self.handle_reset()
            case "stop":
                await self.handle_stop()
            case "stats":
                await self.handle_stats()
            case "mode":
                await self.handle_mode()
            case "model":
                await self.handle_model()
            case "stream":
                await self.handle_stream()
            case "proactive":
                await self.handle_proactive()
            case "enhance":
                await self.handle_enhance()
            case "admin":
                await self.handle_admin()
            case "announcement" | "announce" | "announcements" | "notice":
                await self.handle_announcement()
            case "setting":
                await self.handle_setting()
            case "compact":
                await self.handle_compact()
            case "review-all":
                await self.handle_review_all()
            case _:
                await lang.finish("command.no_argv", self.user_id)

    async def get_group_session(self) -> BaseSession:
        try:
            return get_session_directly(self.group_id)
        except KeyError:
            if self.is_group_enabled():
                await lang.finish("command.not_inited", self.user_id)
            else:
                await lang.finish("command.disabled", self.user_id)


# `chatterbox` 等更长的命令由 alconna 响应器处理，不会注册 nonebot 的命令前缀树，
# `/chatterbox` 会被前缀树解析成 `/chat` + 参数 `terbox` 从而误触发本命令。
# force_whitespace 要求命令与参数之间必须有空白符：`/chat`、`/chat xxx` 照常可用，
# 而 `/chatterbox`、`/chatxxx` 不再命中。
chat = on_command("chat", force_whitespace=True)


@chat.handle()
async def _(
    matcher: Matcher,
    bot: Bot,
    session: async_scoped_session,
    event: Event,
    message: Message = CommandArg(),
    group_id: str = get_group_id(),
    user_id: str = get_user_id(),
) -> None:
    handler = CommandHandler(matcher, bot, session, message, event, group_id, user_id)
    await handler.setup()
    await handler.handle()
