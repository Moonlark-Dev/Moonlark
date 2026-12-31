import inspect
from nonebot.params import Depends
from typing import Any, Optional
import random
from pathlib import Path
from types import ModuleType
from typing import NoReturn
from nonebot import get_driver, get_plugin_by_module_name, get_plugin_config
from nonebot.matcher import Matcher
from nonebot_plugin_larkutils import parse_special_user_id
from nonebot_plugin_larkutils.command import get_command_prefix
from .config import Config
from .exceptions import *
from .loader import LangLoader
from .models import LanguageData, DisplaySetting, GroupLanguageSetting
from nonebot_plugin_orm import get_session, AsyncSession

languages: dict[str, LanguageData] = {}
config = get_plugin_config(Config)
builtin_format = {"__prefix__": get_command_prefix()}


@get_driver().on_startup
async def load_languages() -> None:
    """从语言目录重新载入全部语言键

    键缓存直接保存在内存中（LanguageData.keys），因此这里只需重新构建
    LangLoader 并替换模块级 `languages` 引用即可。
    """
    global languages
    loader = LangLoader(Path(config.language_dir), builtin_format)
    await loader.init()
    await loader.load()
    languages = loader.get_languages()


def get_module_name(module: ModuleType | None) -> str | None:
    if module is None:
        return
    if (plugin := get_plugin_by_module_name(module.__name__)) is None:
        return
    return plugin.name[15:] if plugin.name.startswith("nonebot_plugin_") else plugin.name


def remove_trailing_blank_lines(text: str) -> str:
    """删除文本结尾的空行

    YAML 块标量（如 `|`）会在文本末尾保留换行符，导致渲染或发送时出现多余空行。
    此函数只清理结尾的空行（含仅含空白字符的行），不影响文本中间内容。
    """
    lines = text.splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


def _lookup_key_texts(language: Optional[str], plugin: str, key: str) -> Optional[list[str]]:
    """在内存缓存中查找键文本列表；指定语言缺失时回退到任意语言"""
    if language is not None:
        data = languages.get(language)
        if data is not None:
            value = data.keys.get(plugin, {}).get(key)
            if value is not None:
                return value.text
        return _lookup_key_texts(None, plugin, key)
    for data in languages.values():
        value = data.keys.get(plugin, {}).get(key)
        if value is not None:
            return value.text
    return None


def get_text(language: Optional[str], plugin: str, key: str, *args, **kwargs) -> str:
    texts = _lookup_key_texts(language, plugin, key)
    if texts is None:
        return f"[缺失: {plugin}.{key} ({args}; {kwargs})]"
    text = random.choice(texts)  # nosec B311
    try:
        return remove_trailing_blank_lines(text.format(*args, **kwargs, **builtin_format))
    except (IndexError, KeyError):
        # 位置/关键字参数与占位符风格不匹配时回退到原文，避免异常被 nonebot 吞掉导致整条指令无响应
        return remove_trailing_blank_lines(text)


def get_languages() -> dict[str, LanguageData]:
    return languages


async def set_user_language(user_id: str, language: str) -> None:
    async with get_session() as session:
        user = await session.get(DisplaySetting, user_id)
        if user is None:
            user = DisplaySetting(user_id=user_id, language=language)
        else:
            user.language = language
        await session.merge(user)
        await session.commit()


async def get_user_language(user_id: str, session: AsyncSession) -> str:
    if user_id.startswith("mlsid::") and "--lang" in (args := parse_special_user_id(user_id)):
        lang = args["--lang"]
        if lang == "default":
            lang = "zh_hans"
        return lang
    async with get_session() as session:
        user = await session.get(DisplaySetting, user_id)
        if user is not None:
            language = user.language
        else:
            language = "zh_hans"
    if language not in languages:
        await set_user_language(user_id, language := config.language_index_order[0])
    return language


async def set_group_language(group_id: str, language: str) -> None:
    """设置群聊的语言"""
    async with get_session() as session:
        group = await session.get(GroupLanguageSetting, group_id)
        if group is None:
            group = GroupLanguageSetting(group_id=group_id, language=language)
        else:
            group.language = language
        await session.merge(group)
        await session.commit()


async def get_group_language(group_id: str) -> str:
    """获取群聊的语言，如果不存在则返回默认语言 zh_hans"""
    async with get_session() as session:
        group = await session.get(GroupLanguageSetting, group_id)
        if group is not None:
            language = group.language
        else:
            language = "zh_hans"
    if language not in languages:
        language = config.language_index_order[0]
    return language


class LangHelper:

    def __init__(self, name: str = "") -> None:
        module = inspect.getmodule(inspect.stack()[1][0])
        self.plugin_name = name or get_module_name(module) or ""
        if not self.plugin_name:
            raise InvalidPluginNameException(self.plugin_name)

    async def text(self, key: str, user_id: str | int, *args, **kwargs) -> str:
        session = get_session()
        try:
            language = await get_user_language(str(user_id), session)
        finally:
            await session.close()
        return get_text(language, self.plugin_name, key, *args, **kwargs)

    def get_command_helper(self, base_key: Optional[str] = None, **preformated_keys) -> Any:
        async def _get_command_helper() -> "CommandLangHelper":
            return CommandLangHelper(self, base_key, **preformated_keys)

        return Depends(_get_command_helper)

    async def is_key_exists(self, key: str, user_id: str | int) -> bool:
        return not (await self.text(key, user_id)).startswith("<缺失: ")

    async def send(
        self,
        key: str,
        user_id: str | int,
        *args,
        matcher: Matcher = Matcher(),
        at_sender: bool = True,
        reply_message: bool = False,
        **kwargs,
    ) -> None:
        await matcher.send(
            await self.text(key, user_id, *args, **kwargs), at_sender=at_sender, reply_message=reply_message
        )

    async def finish(
        self,
        key: str,
        user_id: str | int,
        *args,
        matcher: Matcher = Matcher(),
        at_sender: bool = True,
        reply_message: bool = False,
        **kwargs,
    ) -> NoReturn:
        await self.send(key, user_id, *args, **kwargs, at_sender=at_sender, reply_message=reply_message)
        await matcher.finish()

    async def reply(self, key: str, user_id: str | int, *args, **kwargs) -> None:
        await self.send(key, user_id, *args, **kwargs, at_sender=False, reply_message=True)


class CommandLangHelper(LangHelper):

    def __init__(self, parent: LangHelper, base_key: Optional[str] = None, **preformated_keys) -> None:
        self.base_key = base_key
        self.parent = parent
        self.preformated_keys = preformated_keys
        super().__init__(parent.plugin_name)

    def get_key(self, key: str) -> str:
        if self.base_key is not None:
            return ".".join([self.base_key, key])
        return key

    async def text(self, key: str, user_id: str | int, *args, **kwargs) -> str:
        return await super().text(self.get_key(key), user_id, *args, **self.preformated_keys, **kwargs)
