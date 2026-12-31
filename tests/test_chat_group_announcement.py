"""chat 群公告缓存：拉取、总结、落库、meta 注入与相关指令"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Self
from unittest.mock import AsyncMock, MagicMock

import pytest


class _FakeDB:
    def __init__(self, group: Any = None) -> None:
        self.group = group
        self.committed = 0
        self.added: list[Any] = []

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> bool:
        return False

    async def get(self, _model: Any, _key: Any) -> Any:
        return self.group

    async def commit(self) -> None:
        self.committed += 1

    def add(self, obj: Any) -> None:
        self.added.append(obj)
        self.group = obj


def _group(*, enabled: bool = True, cache: Any = "旧摘要") -> Any:
    from nonebot_plugin_chat.models import ChatGroup

    return ChatGroup(
        group_id="qq_10000",
        enabled=True,
        announcement_enabled=enabled,
        announcement_cache=cache,
    )


def _ob11_bot() -> Any:
    from nonebot.adapters.onebot.v11 import Bot as OB11Bot

    bot = MagicMock(spec=OB11Bot)
    bot.call_api = AsyncMock()
    return bot


def _qq_bot() -> Any:
    from nonebot.adapters.qq import Bot as QQBot
    from yarl import URL

    bot = MagicMock(spec=QQBot)
    bot.adapter = MagicMock()
    bot.adapter.get_api_base.return_value = URL("https://api.bot.qq.com")
    bot.get_authorization_header = AsyncMock(return_value={"Authorization": "QQBot token"})
    bot.adapter.request = AsyncMock()
    return bot


def _qq_response(payload: dict[str, Any]) -> Any:
    return SimpleNamespace(status_code=200, content=json.dumps(payload).encode())


def test_format_announcements_supports_both_adapters() -> None:
    from nonebot_plugin_chat.utils.group_announcement import format_group_announcements

    raw = format_group_announcements(
        [
            {
                "type": "instruction",
                "content": "入群请改群名片",
                "pinned": False,
                "publish_time": "2026-12-03T16:20:34+08:00",
                "publisher_name": "群主",
                "images": [],
            },
            {
                "notice_id": "n1",
                "sender_id": 12345,
                "publish_time": 1700000000,
                "message": {"text": "周六晚上八点活动", "images": [{"id": "1"}]},
            },
        ],
    )
    assert "入群须知" in raw
    assert "入群请改群名片" in raw
    assert "群公告" in raw
    assert "周六晚上八点活动" in raw
    assert "1 张图片" in raw


async def test_fetch_ob11_announcements_falls_back_to_underscore_api() -> None:
    from nonebot_plugin_chat.utils.group_announcement import _fetch_ob11_announcements

    bot = _ob11_bot()
    bot.call_api = AsyncMock(
        side_effect=[RuntimeError("not supported"), [{"notice_id": "n1", "message": {"text": "公告"}}]],
    )
    result = await _fetch_ob11_announcements(bot, "10000")
    assert result == [{"notice_id": "n1", "message": {"text": "公告"}}]
    assert bot.call_api.await_args_list[0].args == ("_get_group_notice",)
    assert bot.call_api.await_args_list[1].args == ("get_group_notice",)


async def test_fetch_qq_announcements_paginates() -> None:
    from nonebot_plugin_chat.utils.group_announcement import _fetch_qq_announcements

    bot = _qq_bot()
    bot.adapter.request = AsyncMock(
        side_effect=[
            _qq_response({"announces": [{"content": "第一页"}], "next_cursor": "c2"}),
            _qq_response({"announces": [{"content": "第二页"}], "next_cursor": ""}),
        ],
    )
    result = await _fetch_qq_announcements(bot, "OPENID")
    assert [item["content"] for item in result] == ["第一页", "第二页"]
    assert bot.adapter.request.await_count == 2
    first_request = bot.adapter.request.await_args_list[0].args[0]
    assert first_request.url.path.endswith("/v2/groups/OPENID/announces")
    assert first_request.url.query["limit"] == "50"


async def test_refresh_cache_summarizes_and_saves(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_announcement

    group = _group(enabled=True, cache="旧摘要")
    db = _FakeDB(group)
    monkeypatch.setattr(group_announcement, "get_session", lambda: db)
    monkeypatch.setattr(
        group_announcement,
        "fetch_group_announcements",
        AsyncMock(return_value=[{"type": "announcement", "content": "新公告"}]),
    )
    summarize = AsyncMock(return_value="新摘要")
    monkeypatch.setattr(group_announcement, "summarize_group_announcements", summarize)

    summary = await group_announcement.refresh_group_announcement_cache("qq_10000", _ob11_bot(), "10000")
    assert summary == "新摘要"
    assert group.announcement_cache == "新摘要"
    assert db.committed == 1
    assert summarize.await_count == 1


async def test_refresh_cache_without_announcements_clears_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_announcement

    group = _group(enabled=True, cache="旧摘要")
    db = _FakeDB(group)
    monkeypatch.setattr(group_announcement, "get_session", lambda: db)
    monkeypatch.setattr(group_announcement, "fetch_group_announcements", AsyncMock(return_value=[]))
    summarize = AsyncMock()
    monkeypatch.setattr(group_announcement, "summarize_group_announcements", summarize)

    assert await group_announcement.refresh_group_announcement_cache("qq_10000", _ob11_bot(), "10000") == ""
    assert group.announcement_cache == ""
    summarize.assert_not_awaited()


async def test_meta_text_only_when_enabled_and_cache_exists(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.utils import group_announcement

    group = _group(enabled=True, cache=" 摘要内容 ")
    monkeypatch.setattr(group_announcement, "get_session", lambda: _FakeDB(group))
    assert await group_announcement.get_announcement_meta_text("qq_10000") == "摘要内容"

    group.announcement_enabled = False
    assert await group_announcement.get_announcement_meta_text("qq_10000") is None

    group.announcement_enabled = True
    group.announcement_cache = ""
    assert await group_announcement.get_announcement_meta_text("qq_10000") is None


async def test_generate_session_info_injects_announcement_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.core import processor as processor_module
    from nonebot_plugin_chat.utils import group_announcement, session_metadata, weather

    group = _group(enabled=True, cache="群公告摘要内容")
    monkeypatch.setattr(group_announcement, "get_session", lambda: _FakeDB(group))
    monkeypatch.setattr(session_metadata, "build_group_session_metadata", AsyncMock(return_value=[]))
    monkeypatch.setattr(weather, "get_cached_daily_weather_text", AsyncMock(return_value=""))
    monkeypatch.setattr(weather, "get_weekday_text", MagicMock(return_value="星期日"))
    import importlib

    moonlark_module = importlib.import_module("nonebot_plugin_chat.core.ego.moonlark_main")
    monkeypatch.setattr(moonlark_module.moonlark_main, "get_session_context", AsyncMock(return_value=""))
    session = SimpleNamespace(
        session_id="qq_10000",
        get_session_type=lambda: "group",
        get_session_name=AsyncMock(return_value="测试群"),
    )
    processor = processor_module.MessageProcessor.__new__(processor_module.MessageProcessor)
    processor.session = session
    info = await processor.generate_session_info()
    assert "群公告摘要" in info
    assert "群公告摘要内容" in info
    assert "测试群" in info


async def test_generate_session_info_omits_announcement_when_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_chat.core import processor as processor_module
    from nonebot_plugin_chat.utils import group_announcement, session_metadata, weather

    group = _group(enabled=False, cache="群公告摘要内容")
    monkeypatch.setattr(group_announcement, "get_session", lambda: _FakeDB(group))
    monkeypatch.setattr(session_metadata, "build_group_session_metadata", AsyncMock(return_value=[]))
    monkeypatch.setattr(weather, "get_cached_daily_weather_text", AsyncMock(return_value=""))
    monkeypatch.setattr(weather, "get_weekday_text", MagicMock(return_value="星期日"))
    import importlib

    moonlark_module = importlib.import_module("nonebot_plugin_chat.core.ego.moonlark_main")
    monkeypatch.setattr(moonlark_module.moonlark_main, "get_session_context", AsyncMock(return_value=""))
    session = SimpleNamespace(
        session_id="qq_10000",
        get_session_type=lambda: "group",
        get_session_name=AsyncMock(return_value="测试群"),
    )
    processor = processor_module.MessageProcessor.__new__(processor_module.MessageProcessor)
    processor.session = session
    info = await processor.generate_session_info()
    assert "群公告摘要" not in info
