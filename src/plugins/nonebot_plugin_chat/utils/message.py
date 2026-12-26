from datetime import datetime
from typing import Optional
from nonebot import logger
from nonebot.adapters import Bot
from nonebot.adapters import Event
from nonebot.typing import T_State
from nonebot_plugin_chat.lang import lang
from nonebot_plugin_chat.types import CachedMessage
from nonebot_plugin_larkuser.utils.nickname import get_nickname
from nonebot_plugin_userinfo import get_user_info
from nonebot_plugin_alconna import (
    Emoji,
    Image,
    Other,
    Segment,
    UniMessage,
    Text,
    At,
    Reply,
    Reference,
    File,
    Video,
    image_fetch,
    get_message_id,
)
from nonebot_plugin_larkuser import get_user
from nonebot.exception import ActionFailed
from nonebot.adapters import Message, MessageSegment
from nonebot.adapters.onebot.v11 import Bot as OneBotV11Bot
from nonebot.adapters.onebot.v11 import Message as OneBotV11Message
from nonebot.adapters.onebot.v11 import MessageSegment as OneBotV11Segment


from nonebot_plugin_openai import fetch_message, generate_message

from nonebot_plugin_chat.config import config

MAX_FORWARD_DEPTH = 3

from .image import generate_image_id, get_image_summary
from .file import get_file_summary
from .emoji import QQ_EMOJI_MAP
from .qq_face import (
    QQFaceTag,
    build_face_ext_map,
    contains_face_tag,
    decode_face_ext,
    is_empty_face_id,
    iter_face_tags,
)
from .rich_text import find_fake_rich_text


class MessageParser:
    def __init__(
        self,
        message: UniMessage,
        event: Event,
        bot: Bot,
        state: T_State,
        lang_str: str,
        describe_image: bool = True,
        _forward_depth: int = 0,
        fake_rich_text: Optional[list[str]] = None,
    ) -> None:
        self.message = message
        self.event = event
        self.describe_image = describe_image
        self.user_id = lang_str
        self.bot = bot
        self.state = state
        self.images = []
        self._forward_depth = _forward_depth
        # QQ 官方适配器会把 <faceType=...,faceId=...,ext=...> 转成 Emoji 段并丢掉 ext，
        # 从事件原始正文里把 faceId 对应的描述文本补回来
        raw_content = getattr(event, "content", None)
        self._face_ext_map = build_face_ext_map(raw_content) if isinstance(raw_content, str) else {}
        # 纯文本中伪装成富文本占位符的片段（如用户直接发送 "[图片(img_1)]"），
        # 由嵌套的回复/转发解析共同收集。
        self.fake_rich_text: list[str] = fake_rich_text if fake_rich_text is not None else []

    async def parse(self) -> str:
        return "".join([await self.parse_segment(segment) for segment in self.message])

    async def get_image_description(self, image: Image) -> str:
        description, image_id = await get_image_summary(image, self.event, self.bot, self.state)
        if image_id:
            return await lang.text("parser.image_with_id", self.user_id, image_id, description)
        else:
            return await lang.text("parser.image", self.user_id, description)

    async def parse_image(self, image: Image) -> str:
        if self.describe_image:
            return await self.get_image_description(image)
        else:
            image_raw = await image_fetch(self.event, self.bot, self.state, image)
            if not isinstance(image_raw, bytes):
                return await lang.text("parser.image_failed", self.user_id)
            image_id = await generate_image_id(image_raw)
            self.images.append(image_raw)
            return await lang.text("parser.image_without_desc", self.user_id, image_id)

    async def parse_text(self, text: str) -> str:
        """解析文本中的富文本表情标签（如 QQ 官方的 ``<faceType=...>``）"""
        if not contains_face_tag(text):
            return text
        parts: list[str] = []
        for part in iter_face_tags(text):
            if isinstance(part, QQFaceTag):
                parts.append(await self.parse_face(part.face_id, part.ext))
            else:
                parts.append(part)
        return "".join(parts)

    async def parse_face(self, face_id: str = "", ext: str = "") -> str:
        """解析一个表情，优先使用 ext 中的描述文本，其次按 faceId 查表"""
        face_id = (face_id or "").strip()
        if face_text := (decode_face_ext(ext) or self._face_ext_map.get(face_id)):
            return await lang.text("parser.emoji", self.user_id, face_text)
        if not is_empty_face_id(face_id):
            if emoji_name := QQ_EMOJI_MAP.get(face_id, None):
                return await lang.text("parser.emoji", self.user_id, emoji_name)
            return await lang.text("parser.emoji_unknown", self.user_id, face_id)
        return await lang.text("parser.face_unknown", self.user_id)

    async def parse_segment(self, segment: Segment) -> str:
        if isinstance(segment, Text):
            # 先把 QQ 富文本表情标签还原成可读文本，再收集伪装成富文本占位符的片段
            resolved_text = await self.parse_text(segment.text)
            for placeholder in find_fake_rich_text(resolved_text):
                if placeholder not in self.fake_rich_text:
                    self.fake_rich_text.append(placeholder)
            return resolved_text
        elif isinstance(segment, At):
            return await self.parse_mention(segment)
        elif isinstance(segment, Emoji):
            if segment.name:
                return await lang.text("parser.emoji", self.user_id, segment.name)
            return await self.parse_face(segment.id or "")
        elif isinstance(segment, Image):
            return await self.parse_image(segment)
        elif isinstance(segment, (File, Video)):
            file_type, file_name, description = await get_file_summary(segment, self.event, self.bot, self.state)
            if file_type == "video":
                return await lang.text("parser.video", self.user_id, file_name, description)
            else:
                return await lang.text("parser.file", self.user_id, file_name, description)
        elif isinstance(segment, Reply) and (segment.msg is not None or segment.id is not None):
            return await self.parse_reply(segment)
        elif isinstance(segment, Reference) and isinstance(self.bot, OneBotV11Bot) and segment.id is not None:
            return await self.parse_forawrd_message(segment.id)
        elif isinstance(segment, Other):
            return await self.parse_special_segment(segment.origin)
        else:
            return await lang.text("parser.other", self.user_id, segment.dump())

    async def parse_special_segment(self, segment: MessageSegment) -> str:
        if segment.type == "poke":
            return await lang.text("parser.poke", self.user_id)
        if segment.type in ("face", "emoji"):
            return await self.parse_face(str(segment.data.get("id", "")))
        return await lang.text("parser.other", self.user_id, segment)

    async def parse_forawrd_message(self, ref_id: str) -> str:
        if not isinstance(self.bot, OneBotV11Bot):
            return await lang.text("parser.forward.not_supported", self.user_id)
        if self._forward_depth >= MAX_FORWARD_DEPTH:
            return await lang.text("parser.forward.too_deep", self.user_id)
        try:
            message_list_str = await self.get_forawrd_message_list(ref_id)
        except ActionFailed as e:
            return await lang.text("parser.forward.failed", self.user_id, e)
        if len(message_list_str) > config.forward_summary_threshold:
            try:
                summary = await fetch_message(
                    [
                        generate_message(
                            await lang.text("parser.forward.summary_prompt", self.user_id),
                            "system",
                        ),
                        generate_message(message_list_str, "user"),
                    ],
                    identify="Forward Message Summary",
                )
                return await lang.text("parser.forward.summary", self.user_id, summary)
            except Exception:
                logger.warning("Forward message summary failed, falling back to full list")
        return await lang.text("parser.forward.forward", self.user_id, message_list_str)

    async def get_forawrd_message_list(
        self, ref_id: str
    ) -> str:  # 定义一个异步方法，获取转发消息列表，接收一个ref_id参数，返回字符串类型
        forward = await self.bot.get_forward_msg(id=ref_id)  # 通过机器人获取转发消息，使用ref_id作为标识
        message_list = [
            (
                f"[{datetime.fromtimestamp(msg['time']).strftime('%H:%M:%S')}]"
                f"[{msg['sender']['card'] or msg['sender']['nickname']}]: "
                f"{await self.get_parsed_message(msg['message'])}"
            )
            for msg in forward["messages"]
        ]
        return "\n".join(message_list)

    async def get_parsed_message(self, node_message: list[dict]) -> str:
        uni_message = await parse_dict_message(node_message, self.bot, self.event)
        return await parse_message_to_string(
            uni_message,
            self.event,
            self.bot,
            self.state,
            self.user_id,
            forward_depth=self._forward_depth + 1,
            fake_rich_text=self.fake_rich_text,
        )

    async def parse_mention(self, segment: At) -> str:
        user = await get_user(segment.target)
        if (not user.has_nickname()) and (user_info := await get_user_info(self.bot, self.event, segment.target)):
            nickname = user_info.user_displayname or user_info.user_name
        else:
            nickname = user.get_nickname()
        return f"@{nickname}"

    async def parse_replied_message(self, msg: UniMessage) -> str:
        if msg == self.message:
            return ""
        return await parse_message_to_string(
            msg,
            self.event,
            self.bot,
            self.state,
            self.user_id,
            fake_rich_text=self.fake_rich_text,
        )

    async def parse_reply(self, segment: Reply) -> str:
        logger.info(f"Reply: {segment=} {segment.msg=} {segment.id=}")
        if isinstance(segment.msg, UniMessage):
            if msg := await self.parse_replied_message(segment.msg):
                return await lang.text("parser.reply", self.user_id, msg)
            else:
                return ""
        elif isinstance(segment.msg, Message):
            message = UniMessage.of(message=segment.msg, bot=self.bot)
            logger.info(f"Reply UniMessage: {message=}")
            if msg_str := await self.parse_replied_message(message):
                return await lang.text("parser.reply", self.user_id, msg_str)
            else:
                return ""
            return await lang.text("parser.reply", self.user_id, msg)
        elif segment.msg is not None:
            return await lang.text("parser.reply", self.user_id, segment.msg)
        elif isinstance(self.bot, OneBotV11Bot):
            result = await self.bot.get_msg(message_id=int(segment.id))
            message = await parse_message_to_string(
                await parse_dict_message(result["message"], self.bot),
                self.event,
                self.bot,
                self.state,
                self.user_id,
                fake_rich_text=self.fake_rich_text,
            )
            sender_nickname = await get_nickname(str(result["sender"]["user_id"]), self.bot, self.event)
            return await lang.text("parser.reply_with_sender", self.user_id, message, sender_nickname)
        else:
            return await lang.text("parser.reply_failed", self.user_id, segment.id)


async def parse_dict_message(dict_message: list[dict], bot: Bot, event: Optional[Event] = None) -> UniMessage:
    ob11_message = OneBotV11Message()
    for segment in dict_message:
        ob11_message.append(OneBotV11Segment(**segment))
    uni_message = UniMessage.of(message=ob11_message, bot=bot)
    if event:
        await uni_message.attach_reply(event, bot)
    return uni_message


async def parse_message_to_string(
    message: UniMessage,
    event: Event,
    bot: Bot,
    state: T_State,
    lang_str: str,
    forward_depth: int = 0,
    fake_rich_text: Optional[list[str]] = None,
) -> str:
    parser = MessageParser(
        message,
        event,
        bot,
        state,
        lang_str,
        _forward_depth=forward_depth,
        fake_rich_text=fake_rich_text,
    )
    return await parser.parse()


# async def parse_message_without_parsing_image(message: UniMessage, event: Event, bot: Bot, state: T_State, lang_str: str) -> tuple[str, list[bytes]]:
#     parser = MessageParser(message, event, bot, state, lang_str, False)
#     return (await parser.parse()), parser.images


def generate_message_string(message: CachedMessage) -> str:
    return f"[{message['nickname']}]({message['message_id']}): {message['content']}\n"
