"""工具定义可以在显式启用后使用 Jinja2 模板渲染简介

只有带 ``use_jinja: true`` 的工具定义会走 Jinja2；其余仍用 ``str.format``。
``send_message`` 的注册路径在私聊里也复用群聊工具列表，所以它的简介必须按会话类型渲染。
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _async_tool(name: str) -> Any:
    async def tool(*_args: Any, **_kwargs: Any) -> None:
        return None

    tool.__name__ = name
    return tool


def _loaders() -> list[Any]:
    from nonebot_plugin_gemini.utils.functions import create_function_list as gemini_create
    from nonebot_plugin_openai.utils.functions import create_function_list as openai_create

    return [openai_create, gemini_create]


async def test_send_message_description_renders_by_session_type() -> None:
    """同一个 send_message 工具，群聊与私聊拿到各自的简介与参数说明"""

    async def send_message(message_content: str, reply_message_id: str | None = None) -> str:
        return message_content + (reply_message_id or "")

    for create_function_list in _loaders():
        group = (await create_function_list([send_message], is_group_session=True, is_private=False))[0]
        private = (await create_function_list([send_message], is_group_session=False, is_private=True))[0]

        assert "群聊" in group["description"]
        assert "私聊" not in group["description"]
        assert "群聊" not in private["description"]
        assert "私聊" in private["description"]

        assert "群友" in group["parameters"]["message_content"]["description"]
        assert "群友" not in private["parameters"]["message_content"]["description"]
        # 两种场景都保留 reply_message_id 的原始说明
        assert "消息 ID" in private["parameters"]["reply_message_id"]["description"]


async def test_jinja_rendering_requires_use_jinja_flag(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """未启用标记的工具仍按 str.format 渲染，不会被当成 Jinja 模板"""

    tools_dir = tmp_path / "src" / "prompt" / "__tools__"
    tools_dir.mkdir(parents=True)
    (tools_dir / "plain_tool.yaml").write_text(
        'description: "纯文本工具 {name} / {{ name }}"\n'
        "parameters:\n"
        "  - name: arg\n"
        '    description: "参数 {name}"\n'
        "    type: string\n"
        "    required: true\n",
        encoding="utf-8",
    )
    (tools_dir / "jinja_tool.yaml").write_text(
        "use_jinja: true\n"
        'description: "{% if flag %}开启{% else %}关闭{% endif %} {{ name }}"\n'
        "parameters:\n"
        "  - name: arg\n"
        '    description: "{% if flag %}启用参数{% else %}停用参数{% endif %}"\n'
        "    type: string\n"
        "    required: true\n",
        encoding="utf-8",
    )

    async def plain_tool(arg: str) -> str:
        return arg

    async def jinja_tool(arg: str) -> str:
        return arg

    monkeypatch.chdir(tmp_path)
    for create_function_list in _loaders():
        plain = (await create_function_list([plain_tool], name="X"))[0]
        # 没有 use_jinja 标记：{{ name }} 只是 str.format 转义后的字面量，而非模板变量
        assert plain["description"] == "纯文本工具 X / { name }"
        assert plain["parameters"]["arg"]["description"] == "参数 X"

        jinja = (await create_function_list([jinja_tool], name="X", flag=True))[0]
        assert jinja["description"] == "开启 X"
        assert jinja["parameters"]["arg"]["description"] == "启用参数"


async def test_select_tools_passes_session_type_to_tool_definitions(monkeypatch: pytest.MonkeyPatch) -> None:
    """ToolManager 编制工具列表时把当前会话类型传给模板上下文"""

    from nonebot_plugin_chat.utils import tool_manager as tm_mod

    class _Session:
        def __init__(self, session_type: str) -> None:
            self.session_type = session_type
            self.set_timer = _async_tool("set_timer")

        def get_session_type(self) -> str:
            return self.session_type

        def is_napcat_bot(self) -> bool:
            return False

    class _Processor:
        ENABLE_EMBEDDED_IMAGE = True

        def __init__(self, session_type: str) -> None:
            self.session = _Session(session_type)
            self.sticker_tools = SimpleNamespace(
                save_sticker=_async_tool("save_sticker"),
                send_sticker=_async_tool("send_sticker"),
            )
            self.meme_tools = SimpleNamespace(
                search_meme=_async_tool("search_meme"),
                send_meme=_async_tool("send_meme"),
            )
            self.ai_agent = SimpleNamespace(ask_ai=_async_tool("ask_ai"))
            self.send_message = _async_tool("send_message")
            self.delete_message = _async_tool("delete_message")
            self.leave_for_a_while = _async_tool("leave_for_a_while")
            self.query_image = _async_tool("query_image")

        async def _is_admin_feature_enabled(self) -> bool:
            return False

    captured: list[dict[str, Any]] = []

    async def _fake_create_function_list(_functions: list[Any], **kwargs: Any) -> list[Any]:
        captured.append(kwargs)
        return []

    monkeypatch.setattr(tm_mod, "create_function_list", _fake_create_function_list)

    for session_type, expected in (("group", False), ("private", True)):
        await tm_mod.ToolManager(processor=_Processor(session_type)).select_tools("group")  # type: ignore[arg-type]
        assert captured[-1]["is_private"] is expected
        assert captured[-1]["is_group_session"] is not expected
        assert "emoji_table" in captured[-1]
