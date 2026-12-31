"""OpenAI token 使用统计：usage 提取、落库、聚合与 /token-usage 的展示分支。"""

from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

_LABELS = {
    "token_usage.title": "Token 使用统计",
    "token_usage.window_24h": "近 24 小时",
    "token_usage.window_7d": "近 7 天",
    "token_usage.continued": "（续）",
    "token_usage.columns.identify": "应用标识",
    "token_usage.columns.requests": "请求数",
    "token_usage.columns.input_tokens": "输入 Token",
    "token_usage.columns.output_tokens": "输出 Token",
    "token_usage.columns.cache_rate": "缓存命中率",
    "token_usage.total": "合计",
    "token_usage.no_data": "暂无数据",
    "token_usage.unavailable": "—",
}


class _FakeLang:
    async def text(self, key: str, _user_id: str, *_args: Any, **_kwargs: Any) -> str:
        return _LABELS.get(key, key)


class _Stop(Exception):
    pass


@pytest.fixture
async def usage_db(tmp_path, monkeypatch: pytest.MonkeyPatch):
    from nonebot_plugin_openai.models import TokenUsageRecord
    from nonebot_plugin_openai.utils import usage as usage_module

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'usage.db'}", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(TokenUsageRecord.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(usage_module, "get_session", lambda **_: factory())
    yield factory
    await engine.dispose()


def test_extract_token_usage_supports_openai_and_deepseek_shapes() -> None:
    from openai.types import CompletionUsage
    from openai.types.completion_usage import PromptTokensDetails

    from nonebot_plugin_openai.utils.usage import TokenUsage, extract_token_usage

    openai_usage = CompletionUsage(
        prompt_tokens=100,
        completion_tokens=20,
        total_tokens=120,
        prompt_tokens_details=PromptTokensDetails(cached_tokens=30),
    )
    assert extract_token_usage(openai_usage) == TokenUsage(prompt_tokens=100, completion_tokens=20, cached_tokens=30)
    # DeepSeek 的 prompt_cache_hit_tokens 是 SDK 模型上的额外字段
    assert extract_token_usage(
        {"prompt_tokens": 50, "completion_tokens": 5, "prompt_cache_hit_tokens": 20},
    ) == TokenUsage(prompt_tokens=50, completion_tokens=5, cached_tokens=20)
    # 部分兼容网关使用 input/output 字段
    assert extract_token_usage({"input_tokens": 7, "output_tokens": 3}) == TokenUsage(
        prompt_tokens=7,
        completion_tokens=3,
        cached_tokens=0,
    )
    assert extract_token_usage(None) == TokenUsage()


async def test_record_and_aggregate_by_identify_and_window(usage_db) -> None:
    from nonebot_plugin_openai.utils import usage as usage_module
    from nonebot_plugin_openai.utils.usage import WindowUsage

    now = datetime(2026, 12, 26, 12, 0, 0)
    await usage_module.record_token_usage(
        "Chat",
        "model-a",
        {"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 40}},
        recorded_at=now - timedelta(hours=1),
    )
    await usage_module.record_token_usage(
        "Chat",
        "model-a",
        {"prompt_tokens": 50, "completion_tokens": 10},
        recorded_at=now - timedelta(days=2),
    )
    # 8 天前的记录应被忽略；24 小时内与近 7 天分别聚合
    await usage_module.record_token_usage(
        "Summary",
        "model-b",
        {"prompt_tokens": 10, "completion_tokens": 5},
        recorded_at=now - timedelta(days=8),
    )

    result = await usage_module.get_identify_usage(now=now)

    assert [item.identify for item in result] == ["Chat"]
    chat = result[0]
    assert chat.last_24h == WindowUsage(requests=1, prompt_tokens=100, completion_tokens=20, cached_tokens=40)
    assert chat.last_7d == WindowUsage(requests=2, prompt_tokens=150, completion_tokens=30, cached_tokens=40)
    assert chat.last_24h.cache_hit_rate == pytest.approx(40.0)
    assert WindowUsage(requests=1).cache_hit_rate is None


async def test_results_sorted_by_7d_total_tokens(usage_db) -> None:
    from nonebot_plugin_openai.utils import usage as usage_module

    now = datetime(2026, 12, 26, 12, 0, 0)
    await usage_module.record_token_usage(
        "Small",
        "m",
        {"prompt_tokens": 10, "completion_tokens": 5},
        recorded_at=now - timedelta(hours=1),
    )
    await usage_module.record_token_usage(
        "Large",
        "m",
        {"prompt_tokens": 100, "completion_tokens": 50},
        recorded_at=now - timedelta(hours=2),
    )
    result = await usage_module.get_identify_usage(now=now)
    assert [item.identify for item in result] == ["Large", "Small"]


def _make_usages(count: int):
    from nonebot_plugin_openai.utils.usage import IdentifyUsage, WindowUsage

    return [
        IdentifyUsage(
            identify=f"Application {index:02d} " + "x" * 30,
            last_24h=WindowUsage(requests=1, prompt_tokens=1000, completion_tokens=200, cached_tokens=100),
            last_7d=WindowUsage(requests=2, prompt_tokens=2000, completion_tokens=400, cached_tokens=200),
        )
        for index in range(count)
    ]


async def test_markdown_tables_are_split_before_qq_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.commands import token_usage as command

    monkeypatch.setattr(command, "lang", _FakeLang())
    view = await command.build_usage_view("user", _make_usages(30))

    messages = command.build_usage_markdown_messages(view, max_length=1000)

    assert len(messages) > 2
    assert all(len(message) <= 1000 for message in messages)
    joined = "\n".join(messages)
    for usage in _make_usages(30):
        assert usage.identify in joined
    # 每个窗口的合计行只出现一次
    assert joined.count("| 合计 |") == 2
    # 分片消息重复表头
    assert joined.count("| 应用标识 |") > 2


async def test_markdown_contains_expected_values(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.commands import token_usage as command
    from nonebot_plugin_openai.utils.usage import IdentifyUsage, WindowUsage

    monkeypatch.setattr(command, "lang", _FakeLang())
    usages = [
        IdentifyUsage(
            identify="Chat",
            last_24h=WindowUsage(requests=3, prompt_tokens=1200, completion_tokens=300, cached_tokens=600),
            last_7d=WindowUsage(requests=10, prompt_tokens=4000, completion_tokens=900, cached_tokens=1000),
        ),
    ]
    view = await command.build_usage_view("user", usages)

    markdown = "\n".join(command.build_usage_markdown_messages(view))

    assert "Token 使用统计" in markdown
    assert "近 24 小时" in markdown
    assert "近 7 天" in markdown
    assert "| Chat | 3 | 1,200 | 300 | 50.0% |" in markdown
    assert "| Chat | 10 | 4,000 | 900 | 25.0% |" in markdown
    assert "| 合计 | 3 | 1,200 | 300 | 50.0% |" in markdown
    assert "| 合计 | 10 | 4,000 | 900 | 25.0% |" in markdown


async def test_empty_usage_renders_no_data(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.commands import token_usage as command

    monkeypatch.setattr(command, "lang", _FakeLang())
    view = await command.build_usage_view("user", [])
    messages = command.build_usage_markdown_messages(view)
    assert len(messages) == 1
    assert "暂无数据" in messages[0]
    assert "|" not in messages[0]


class _RecordingMessage:
    def __init__(self, sent: list[tuple[str, Any]]) -> None:
        self.sent = sent
        self.kind = ""
        self.payload: Any = None

    def style(self, text: str, _style: str) -> "_RecordingMessage":
        self.kind = "markdown"
        self.payload = text
        return self

    def image(self, raw: bytes) -> "_RecordingMessage":
        self.kind = "image"
        self.payload = raw
        return self

    def text(self, text: str) -> "_RecordingMessage":
        self.kind = "text"
        self.payload = text
        return self

    async def send(self, **_kwargs: Any) -> None:
        self.sent.append((self.kind, self.payload))


async def test_qq_adapter_sends_markdown_table(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot.adapters.qq import Bot as QQBot

    from nonebot_plugin_openai.commands import token_usage as command

    monkeypatch.setattr(command, "lang", _FakeLang())
    sent: list[tuple[str, Any]] = []
    monkeypatch.setattr(command, "UniMessage", lambda: _RecordingMessage(sent))
    view = await command.build_usage_view("user", _make_usages(2))

    await command.send_usage_report(MagicMock(spec=QQBot), MagicMock(), "user", view)

    assert sent
    assert all(kind == "markdown" for kind, _ in sent)
    assert "| 应用标识 | 请求数 | 输入 Token | 输出 Token | 缓存命中率 |" in sent[0][1]


async def test_other_adapter_sends_rendered_image(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.commands import token_usage as command

    monkeypatch.setattr(command, "lang", _FakeLang())
    sent: list[tuple[str, Any]] = []
    monkeypatch.setattr(command, "UniMessage", lambda: _RecordingMessage(sent))
    render = AsyncMock(return_value=b"fake-image")
    monkeypatch.setattr(command, "render_template", render)
    view = await command.build_usage_view("user", _make_usages(2))

    await command.send_usage_report(MagicMock(), MagicMock(), "user", view)

    assert sent == [("image", b"fake-image")]
    render.assert_awaited_once()
    assert render.await_args.args[0] == "openai_token_usage.html.jinja"
    assert render.await_args.args[1] == "Token 使用统计"
    assert render.await_args.args[2] == "user"
    assert render.await_args.args[3] == {"view": view}
    assert render.await_args.kwargs["viewport"] == {"width": 800, "height": 10}


async def test_other_adapter_falls_back_to_text_when_render_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.commands import token_usage as command

    monkeypatch.setattr(command, "lang", _FakeLang())
    sent: list[tuple[str, Any]] = []
    monkeypatch.setattr(command, "UniMessage", lambda: _RecordingMessage(sent))
    monkeypatch.setattr(command, "render_template", AsyncMock(side_effect=RuntimeError("browser unavailable")))
    view = await command.build_usage_view("user", _make_usages(1))

    await command.send_usage_report(MagicMock(), MagicMock(), "user", view)

    assert sent
    assert sent[0][0] == "text"
    assert "| Application 00" in sent[0][1]


async def test_command_requires_superuser(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.commands import token_usage as command

    class _FakeFinishLang(_FakeLang):
        async def finish(self, key: str, _user_id: str, *_args: Any, **_kwargs: Any) -> None:
            raise _Stop(key)

    monkeypatch.setattr(command, "lang", _FakeFinishLang())
    usage_query = AsyncMock()
    monkeypatch.setattr(command, "get_identify_usage", usage_query)

    with pytest.raises(_Stop):
        await command.handle_token_usage(
            bot=MagicMock(),
            event=MagicMock(),
            is_superuser=False,
            user_id="user",
        )

    usage_query.assert_not_awaited()


async def test_non_stream_request_records_usage(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.utils import chat as chat_module

    recorded: list[tuple[str, str, Any]] = []

    async def fake_record(identify: str, model: str, usage: Any) -> None:
        recorded.append((identify, model, usage))

    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, prompt_tokens_details=None)
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="hi", tool_calls=None))],
        usage=usage,
    )

    async def fake_create(**_kwargs: Any) -> Any:
        return completion

    monkeypatch.setattr(chat_module, "record_token_usage", fake_record)
    monkeypatch.setattr(chat_module.client.chat.completions, "create", fake_create)
    session = chat_module.LLMRequestSession(
        messages=[{"role": "user", "content": "hi"}],
        func_index={},
        model="test-model",
        kwargs={},
        identify="Chat",
    )

    outputs = [message async for message in session.fetch_llm_response()]

    assert outputs == ["hi"]
    assert recorded == [("Chat", "test-model", usage)]


async def test_stream_request_asks_for_usage_and_records_it(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_openai.utils import chat as chat_module

    recorded: list[tuple[str, str, Any]] = []

    async def fake_record(identify: str, model: str, usage: Any) -> None:
        recorded.append((identify, model, usage))

    usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=5,
        prompt_tokens_details=SimpleNamespace(cached_tokens=2),
    )

    class _FakeStream:
        def __init__(self, chunks: list[Any]) -> None:
            self._iterator = iter(chunks)

        def __aiter__(self) -> "_FakeStream":
            return self

        async def __anext__(self) -> Any:
            try:
                return next(self._iterator)
            except StopIteration:
                raise StopAsyncIteration

    chunks = [
        SimpleNamespace(
            choices=[SimpleNamespace(delta=SimpleNamespace(content="hi", tool_calls=None))],
            usage=None,
        ),
        SimpleNamespace(choices=[], usage=usage),
    ]
    captured: dict[str, Any] = {}

    async def fake_create(**kwargs: Any) -> _FakeStream:
        captured.update(kwargs)
        return _FakeStream(chunks)

    monkeypatch.setattr(chat_module, "record_token_usage", fake_record)
    monkeypatch.setattr(chat_module.client.chat.completions, "create", fake_create)
    session = chat_module.LLMRequestSession(
        messages=[{"role": "user", "content": "hi"}],
        func_index={},
        model="test-model",
        kwargs={},
        identify="StreamChat",
        stream=True,
    )

    outputs = [message async for message in session.fetch_llm_response()]

    assert outputs == ["hi"]
    assert captured["stream"] is True
    assert captured["stream_options"] == {"include_usage": True}
    assert recorded == [("StreamChat", "test-model", usage)]
