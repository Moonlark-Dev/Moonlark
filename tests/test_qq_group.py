"""QQ 官方 Bot 群聊信息与群成员缓存（nonebot_plugin_qq_group）的回归测试。

覆盖点：

- 群基本信息接口的字段映射与错误码（11253 无权限、429 频率限制）到异常类型的映射；
- 群成员列表按 lastseen 近 14 天活跃记录生成、主账号到 openid 的还原与昵称解析；
- 群成员缓存的写入 / 淘汰；
- 用群成员昵称补全 GuestUser（未注册用户）与昵称为空的已注册用户；
- 「昵称 -> 成员 openid」映射优先使用 Moonlark 昵称，供 Chat 解析 @ 使用；
- 群名称优先读取缓存，未过期时不调用接口。
"""

import json
from datetime import datetime, timedelta
from unittest.mock import MagicMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture(autouse=True)
def fast_throttle(monkeypatch):
    """去掉接口节流等待，避免测试变慢"""
    from nonebot_plugin_qq_group import client

    monkeypatch.setattr(client._info_throttle, "_min_interval", 0.0)


@pytest.fixture
async def db(monkeypatch):
    """把缓存模块的数据库会话替换为临时内存数据库"""
    from nonebot_plugin_qq_group import cache, fallback
    from nonebot_plugin_qq_group.models import QQGroupInfo
    from nonebot_plugin_last_seen.models import LastSeenRecord  # ruff: ignore[unused-import]  确保建表
    from nonebot_plugin_message_summary.models import GroupMessage  # ruff: ignore[unused-import]  确保建表
    from nonebot_plugin_larkuser.models import GuestUser, UserData  # ruff: ignore[unused-import]  确保建表
    from nonebot_plugin_larkutils.models import MainAccountMapping  # ruff: ignore[unused-import]  确保建表

    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    async with engine.begin() as conn:
        await conn.run_sync(QQGroupInfo.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(cache, "get_session", lambda **_: factory())
    monkeypatch.setattr(fallback, "get_session", lambda **_: factory())
    yield factory
    await engine.dispose()


def _bot() -> MagicMock:
    bot = MagicMock()
    bot.self_id = "bot-1"
    return bot


class _FakeAdapter:
    """只返回固定响应的 QQ 适配器替身"""

    def __init__(self, response) -> None:
        self.response = response
        self.requests = []

    def get_api_base(self):
        from nonebot.drivers import URL

        return URL("https://api.sgroup.qq.com")

    async def request(self, request):
        self.requests.append(request)
        return self.response


class _FakeQQBot:
    """最小化的 QQ 官方 Bot 替身"""

    def __init__(self, response) -> None:
        self.adapter = _FakeAdapter(response)
        self.self_id = "bot-1"

    async def get_authorization_header(self) -> dict[str, str]:
        return {"Authorization": "QQBot test-token"}


def _json_response(payload, status_code: int = 200):
    from nonebot.drivers import Response

    return Response(status_code, content=json.dumps(payload).encode())


# ── 群基本信息接口 ──


@pytest.mark.asyncio
async def test_fetch_group_info_maps_fields() -> None:
    from nonebot_plugin_qq_group.client import fetch_group_info

    bot = _FakeQQBot(
        _json_response(
            {
                "group_openid": "group-openid",
                "group_name": "读书分享会",
                "group_finger_memo": "每周共读一本好书",
                "group_member_num": 256,
            },
        ),
    )
    info = await fetch_group_info(bot, "group-openid")
    assert (info.group_name, info.description, info.member_count) == ("读书分享会", "每周共读一本好书", 256)
    assert str(bot.adapter.requests[0].url).endswith("/v2/groups/group-openid/info")


@pytest.mark.asyncio
async def test_fetch_group_info_maps_permission_error() -> None:
    from nonebot_plugin_qq_group.client import QQGroupPermissionError, fetch_group_info

    bot = _FakeQQBot(_json_response({"code": 11253, "message": "应用无接口访问权限"}, status_code=403))
    with pytest.raises(QQGroupPermissionError) as exc_info:
        await fetch_group_info(bot, "group-openid")
    assert exc_info.value.code == 11253


@pytest.mark.asyncio
async def test_fetch_group_info_maps_rate_limit() -> None:
    from nonebot.drivers import Response
    from nonebot_plugin_qq_group.client import QQGroupRateLimitError, fetch_group_info

    bot = _FakeQQBot(Response(429, content=b""))
    with pytest.raises(QQGroupRateLimitError):
        await fetch_group_info(bot, "group-openid")


@pytest.mark.asyncio
async def test_client_no_longer_exposes_member_list_api() -> None:
    """群成员列表接口已被移除，不再通过 /members 拉取"""
    from nonebot_plugin_qq_group import client

    assert not hasattr(client, "fetch_group_members_page")
    assert not hasattr(client, "fetch_all_group_members")
    assert not hasattr(client, "parse_group_member")


# ── lastseen 活跃成员 ──


@pytest.mark.asyncio
async def test_fetch_group_members_from_last_seen(db) -> None:
    from nonebot_plugin_last_seen.models import LastSeenRecord
    from nonebot_plugin_larkuser.models import GuestUser, UserData
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_message_summary.models import GroupMessage
    from nonebot_plugin_qq_group.fallback import fetch_group_members_from_last_seen

    now = datetime.now()
    async with db() as session:
        # 未绑定用户：lastseen 按平台 ID（openid）记录，近期消息带发送者昵称
        session.add(
            LastSeenRecord(user_id="openid-1", session_id="qq_group-openid", last_seen=now - timedelta(minutes=1)),
        )
        session.add(
            GroupMessage(
                message="早",
                sender_nickname="甲",
                user_id="openid-1",
                platform_user_id="openid-1",
                group_id="qq_group-openid",
            ),
        )
        # 已绑定主账号：新记录按平台 ID 写入（openid-2），旧的主账号记录按主账号汇总去重
        session.add(MainAccountMapping(user_id="openid-2", main_account="10001"))
        session.add(
            LastSeenRecord(user_id="openid-2", session_id="qq_group-openid", last_seen=now - timedelta(minutes=2)),
        )
        session.add(LastSeenRecord(user_id="10001", session_id="qq_group-openid", last_seen=now - timedelta(minutes=3)))
        session.add(
            GroupMessage(
                message="你好",
                sender_nickname="乙",
                user_id="10001",
                platform_user_id="openid-2",
                group_id="qq_group-openid",
            ),
        )
        # 只有旧的主账号记录（无近期消息）：按主账号映射回非纯数字子账号，昵称取主账号 Moonlark 昵称
        session.add(LastSeenRecord(user_id="10002", session_id="qq_group-openid", last_seen=now - timedelta(minutes=4)))
        session.add(MainAccountMapping(user_id="openid-3", main_account="10002"))
        session.add(MainAccountMapping(user_id="10003", main_account="10002"))
        session.add(UserData(user_id="10002", nickname="丙", register_time=now, config="{}"))
        # 新记录直接是平台 ID（openid），昵称取主账号的 Moonlark 昵称
        session.add(MainAccountMapping(user_id="openid-5", main_account="10005"))
        session.add(
            LastSeenRecord(user_id="openid-5", session_id="qq_group-openid", last_seen=now - timedelta(minutes=5)),
        )
        session.add(UserData(user_id="10005", nickname="戊", register_time=now, config="{}"))
        # 兼容不带 qq_ 前缀的历史 session_id；昵称取 GuestUser
        session.add(LastSeenRecord(user_id="10004", session_id="group-openid", last_seen=now - timedelta(days=4)))
        session.add(GuestUser(user_id="10004", nickname="丁"))
        # 超过 14 天、其他群与全局记录都不计入
        session.add(
            LastSeenRecord(user_id="openid-old", session_id="qq_group-openid", last_seen=now - timedelta(days=15)),
        )
        session.add(LastSeenRecord(user_id="openid-other", session_id="qq_other-group", last_seen=now))
        session.add(LastSeenRecord(user_id="global-user", session_id="global", last_seen=now))
        await session.commit()

    members = await fetch_group_members_from_last_seen("group-openid")
    assert [member.member_openid for member in members] == ["openid-1", "openid-2", "openid-3", "openid-5", "10004"]
    assert {member.member_openid: member.nickname for member in members} == {
        "openid-1": "甲",
        "openid-2": "乙",
        "openid-3": "丙",
        "openid-5": "戊",
        "10004": "丁",
    }


@pytest.mark.asyncio
async def test_fetch_group_members_from_last_seen_empty(db) -> None:
    from nonebot_plugin_qq_group.fallback import fetch_group_members_from_last_seen

    assert await fetch_group_members_from_last_seen("unknown-group") == []


@pytest.mark.asyncio
async def test_fetch_group_members_from_last_seen_without_plugin(monkeypatch) -> None:
    from nonebot_plugin_qq_group import fallback

    monkeypatch.setattr(fallback, "_load_last_seen_query", lambda: None)
    assert await fallback.fetch_group_members_from_last_seen("group-openid") == []


# ── 昵称补全 ──


@pytest.mark.asyncio
async def test_fill_user_nicknames_creates_guest_user(db) -> None:
    from nonebot_plugin_larkuser.models import GuestUser
    from nonebot_plugin_qq_group.cache import fill_user_nicknames
    from nonebot_plugin_qq_group.types import QQGroupMemberInfo

    updated = await fill_user_nicknames(
        [
            QQGroupMemberInfo(member_openid="guest-1", nickname="阳光小助手"),
            QQGroupMemberInfo(member_openid="bot-1", nickname="Moonlark", is_bot=True),
        ],
    )
    assert updated == 1
    async with db() as session:
        assert (await session.get(GuestUser, "guest-1")).nickname == "阳光小助手"
        assert await session.get(GuestUser, "bot-1") is None


@pytest.mark.asyncio
async def test_fill_user_nicknames_updates_changed_guest_nickname(db) -> None:
    from nonebot_plugin_larkuser.models import GuestUser
    from nonebot_plugin_qq_group.cache import fill_user_nicknames
    from nonebot_plugin_qq_group.types import QQGroupMemberInfo

    async with db() as session:
        session.add(GuestUser(user_id="guest-1", nickname="旧昵称"))
        await session.commit()

    await fill_user_nicknames([QQGroupMemberInfo(member_openid="guest-1", nickname="新昵称")])
    async with db() as session:
        assert (await session.get(GuestUser, "guest-1")).nickname == "新昵称"


@pytest.mark.asyncio
async def test_fill_user_nicknames_fills_empty_registered_nickname(db) -> None:
    from nonebot_plugin_larkuser.models import UserData
    from nonebot_plugin_qq_group.cache import NICK_SOURCE_GROUP_MEMBER, NICK_SOURCE_KEY, fill_user_nicknames
    from nonebot_plugin_qq_group.types import QQGroupMemberInfo

    async with db() as session:
        session.add(UserData(user_id="user-1", nickname="", register_time=datetime.now(), config="{}"))
        await session.commit()

    assert await fill_user_nicknames([QQGroupMemberInfo(member_openid="user-1", nickname="已注册用户")]) == 1
    async with db() as session:
        user = await session.get(UserData, "user-1")
        assert user.nickname == "已注册用户"
        assert json.loads(user.config)[NICK_SOURCE_KEY] == NICK_SOURCE_GROUP_MEMBER


@pytest.mark.asyncio
async def test_fill_user_nicknames_keeps_user_set_nickname(db) -> None:
    from nonebot_plugin_larkuser.models import GuestUser, UserData
    from nonebot_plugin_qq_group.cache import fill_user_nicknames
    from nonebot_plugin_qq_group.types import QQGroupMemberInfo

    async with db() as session:
        session.add(UserData(user_id="user-1", nickname="我自己设置的昵称", register_time=datetime.now(), config="{}"))
        await session.commit()

    assert await fill_user_nicknames([QQGroupMemberInfo(member_openid="user-1", nickname="QQ 昵称")]) == 0
    async with db() as session:
        assert (await session.get(UserData, "user-1")).nickname == "我自己设置的昵称"
        assert await session.get(GuestUser, "user-1") is None


# ── 缓存读写 ──


@pytest.mark.asyncio
async def test_refresh_group_members_stores_and_prunes(db, monkeypatch) -> None:
    from nonebot_plugin_qq_group import cache
    from nonebot_plugin_qq_group.types import QQGroupMemberInfo

    async def first_sync(group_openid: str):
        return [
            QQGroupMemberInfo(member_openid="openid-1", nickname="AAA", role="owner"),
            QQGroupMemberInfo(member_openid="openid-2", nickname="BBB"),
        ]

    monkeypatch.setattr(cache, "fetch_group_members_from_last_seen", first_sync)
    await cache.refresh_group_members(_bot(), "group-openid")
    members = await cache.get_cached_group_members("group-openid")
    assert {member.member_openid for member in members} == {"openid-1", "openid-2"}
    assert (await cache.get_group_member("group-openid", "openid-1")).role == "owner"

    async def second_sync(group_openid: str):
        return [QQGroupMemberInfo(member_openid="openid-2", nickname="BBB-新")]

    monkeypatch.setattr(cache, "fetch_group_members_from_last_seen", second_sync)
    await cache.refresh_group_members(_bot(), "group-openid")
    members = await cache.get_cached_group_members("group-openid")
    assert [member.member_openid for member in members] == ["openid-2"]
    assert members[0].nickname == "BBB-新"


@pytest.mark.asyncio
async def test_refresh_group_members_derives_from_last_seen(db) -> None:
    """refresh_group_members 直接以 lastseen 活跃成员重建缓存，不再调用 /members 接口"""
    from nonebot_plugin_last_seen.models import LastSeenRecord
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_qq_group import cache

    now = datetime.now()
    async with db() as session:
        session.add(LastSeenRecord(user_id="openid-1", session_id="qq_group-openid", last_seen=now))
        session.add(LastSeenRecord(user_id="openid-2", session_id="qq_group-openid", last_seen=now - timedelta(days=2)))
        # 旧的主账号记录会与新平台 ID 记录按主账号汇总成一个成员
        session.add(LastSeenRecord(user_id="10001", session_id="qq_group-openid", last_seen=now - timedelta(days=3)))
        session.add(
            LastSeenRecord(user_id="openid-old", session_id="qq_group-openid", last_seen=now - timedelta(days=20)),
        )
        session.add(MainAccountMapping(user_id="openid-2", main_account="10001"))
        await session.commit()

    members = await cache.refresh_group_members(_bot(), "group-openid")
    assert [member.member_openid for member in members] == ["openid-1", "openid-2"]
    cached = await cache.get_cached_group_members("group-openid")
    assert [member.member_openid for member in cached] == ["openid-1", "openid-2"]
    assert (await cache.get_group_record("group-openid")).members_synced_at is not None

    # 活跃窗口过期后再次刷新会淘汰旧成员
    async with db() as session:
        record = await session.get(LastSeenRecord, {"user_id": "openid-1", "session_id": "qq_group-openid"})
        record.last_seen = now - timedelta(days=15)
        await session.commit()
    members = await cache.refresh_group_members(_bot(), "group-openid")
    assert [member.member_openid for member in members] == ["openid-2"]


@pytest.mark.asyncio
async def test_get_group_member_nickname_map_prefers_moonlark_nickname(db) -> None:
    from nonebot_plugin_last_seen.models import LastSeenRecord
    from nonebot_plugin_larkuser.models import GuestUser, UserData
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_qq_group import cache

    now = datetime.now()
    async with db() as session:
        session.add(UserData(user_id="a1", nickname="自设昵称", register_time=now, config="{}"))
        session.add(LastSeenRecord(user_id="a1", session_id="qq_group-openid", last_seen=now))
        session.add(LastSeenRecord(user_id="a2", session_id="qq_group-openid", last_seen=now - timedelta(minutes=1)))
        session.add(GuestUser(user_id="a2", nickname="只有 QQ 昵称"))
        session.add(LastSeenRecord(user_id="a3", session_id="qq_group-openid", last_seen=now - timedelta(minutes=2)))
        session.add(MainAccountMapping(user_id="openid-3", main_account="a3"))
        await session.commit()

    await cache.refresh_group_members(_bot(), "group-openid")

    # 已注册用户保留自己的昵称；未注册用户使用群昵称
    async with db() as session:
        assert (await session.get(UserData, "a1")).nickname == "自设昵称"
        assert (await session.get(GuestUser, "a2")).nickname == "只有 QQ 昵称"

    assert await cache.get_group_member_nickname_map("group-openid") == {
        "自设昵称": "a1",
        "只有 QQ 昵称": "a2",
    }


@pytest.mark.asyncio
async def test_get_group_member_nickname_map_is_empty_without_cache(db) -> None:
    from nonebot_plugin_qq_group import cache

    assert await cache.get_group_member_nickname_map("unknown-group") == {}


# ── 群名称缓存 ──


@pytest.mark.asyncio
async def test_get_group_name_uses_cache(db, monkeypatch) -> None:
    from nonebot_plugin_qq_group import cache
    from nonebot_plugin_qq_group.types import QQGroupInfo

    async def sync_info(bot, group_openid):
        return QQGroupInfo(group_openid=group_openid, group_name="读书分享会", member_count=3)

    monkeypatch.setattr(cache, "fetch_group_info", sync_info)
    assert await cache.refresh_group_info(_bot(), "group-openid") is not None
    assert await cache.get_group_name(_bot(), "group-openid") == "读书分享会"

    async def unexpected(*args, **kwargs):
        raise AssertionError("缓存未过期时不应调用接口")

    monkeypatch.setattr(cache, "fetch_group_info", unexpected)
    assert await cache.get_group_name(_bot(), "group-openid") == "读书分享会"


@pytest.mark.asyncio
async def test_get_group_name_refreshes_when_cache_expired(db, monkeypatch) -> None:
    from nonebot_plugin_qq_group import cache
    from nonebot_plugin_qq_group.models import QQGroupInfo as QQGroupInfoModel
    from nonebot_plugin_qq_group.types import QQGroupInfo

    async with db() as session:
        session.add(
            QQGroupInfoModel(
                group_openid="group-openid",
                group_name="旧群名",
                info_updated_at=datetime.now() - timedelta(days=7),
            ),
        )
        await session.commit()

    async def sync_info(bot, group_openid):
        return QQGroupInfo(group_openid=group_openid, group_name="新群名")

    monkeypatch.setattr(cache, "fetch_group_info", sync_info)
    assert await cache.get_group_name(_bot(), "group-openid") == "新群名"


@pytest.mark.asyncio
async def test_refresh_group_info_records_error(db, monkeypatch) -> None:
    from nonebot_plugin_qq_group import cache
    from nonebot_plugin_qq_group.client import QQGroupPermissionError
    from nonebot_plugin_qq_group.models import QQGroupInfo

    async def denied(bot, group_openid):
        raise QQGroupPermissionError("应用没有该群接口的访问权限（11253）", code=11253)

    monkeypatch.setattr(cache, "fetch_group_info", denied)
    assert await cache.refresh_group_info(_bot(), "group-openid") is None
    async with db() as session:
        record = await session.get(QQGroupInfo, {"group_openid": "group-openid"})
        assert "11253" in record.last_error
        assert record.info_updated_at is not None


@pytest.mark.asyncio
async def test_sync_all_groups_skips_fresh_cache(db, monkeypatch) -> None:
    from nonebot_plugin_qq_group import cache
    from nonebot_plugin_qq_group.models import QQGroupInfo

    async with db() as session:
        session.add(QQGroupInfo(group_openid="fresh-group", bot_id="bot-1", members_synced_at=datetime.now()))
        await session.commit()

    async def unexpected(*args, **kwargs):
        raise AssertionError("缓存新鲜时不应触发同步")

    monkeypatch.setattr(cache, "refresh_group_members", unexpected)
    await cache.sync_all_groups()


# ── Message Summary 记录 platform_user_id（为 lastseen 还原 openid 提供补充） ──


@pytest.mark.asyncio
async def test_recorder_stores_platform_user_id(db, monkeypatch) -> None:
    """Message Summary 记录群消息时把 event.get_user_id() 写进 platform_user_id"""
    from unittest.mock import AsyncMock, MagicMock

    from sqlalchemy import select

    import nonebot_plugin_message_summary.matcher as module
    from nonebot_plugin_message_summary.models import GroupMessage

    class _Config:
        data: list = []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    event = MagicMock()
    event.raw_message = "你好"
    event.message = "你好"
    event.sender.nickname = "甲"
    event.get_user_id.return_value = "openid-1"

    monkeypatch.setattr(module, "get_config", lambda: _Config())
    monkeypatch.setattr(module.recorder, "finish", AsyncMock())

    # handlers 里存的是 Dependent，取 .call 拿到原始处理函数
    handler = module.recorder.handlers[0].call
    async with db() as session:
        await handler(event=event, session=session, bot=None, state={}, group_id="qq_group-openid")

    async with db() as session:
        record = (await session.scalars(select(GroupMessage))).one()
    assert record.platform_user_id == "openid-1"
    assert record.user_id == "openid-1"
    assert record.group_id == "qq_group-openid"
