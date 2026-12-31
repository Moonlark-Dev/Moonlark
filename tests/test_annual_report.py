from __future__ import annotations

import json
from datetime import date, datetime
from unittest.mock import patch

import pytest


async def _seed_user(
    user_id: str,
    *,
    nickname: str,
    fav: float,
    register_time: datetime | None,
    experience: int = 500,
    vimcoin: float = 250.0,
) -> None:
    from nonebot_plugin_larkuser.models import UserData
    from nonebot_plugin_orm import get_session

    async with get_session() as session:
        await session.merge(
            UserData(
                user_id=user_id,
                nickname=nickname,
                register_time=register_time,
                experience=experience,
                vimcoin=vimcoin,
                health=100.0,
                death_count=0,
                favorability=fav,
                config="{}",
            ),
        )
        await session.commit()


async def test_unregistered_user_cannot_generate_report() -> None:
    from nonebot_plugin_annual_report.collector import UserNotRegisteredError, collect_annual_report_data

    with pytest.raises(UserNotRegisteredError):
        await collect_annual_report_data("unreg_user_999", 2026)


async def test_tier1_stranger_gets_keyword_only_never_letter() -> None:
    from nonebot_plugin_annual_report.letter import AnnualKeywordOutput
    from nonebot_plugin_annual_report.renderer import render_annual_report_html
    from nonebot_plugin_annual_report.service import get_or_generate_report

    uid = "ar_stranger_001"
    await _seed_user(
        uid,
        nickname="初见旅人",
        fav=0.004,
        register_time=datetime(2026, 11, 20, 10, 0),  # ruff: ignore[call-datetime-without-tzinfo]
    )

    seen_identifies: list[str] = []

    async def fake_fetch_json(_messages: object, response_format: type, **kwargs: object) -> object:
        seen_identifies.append(str(kwargs.get("identify", "")))
        assert response_format is AnnualKeywordOutput
        return AnnualKeywordOutput(keyword="初绽星光", subtitle="刚刚与月月擦肩而过的新旅人。")

    with patch("nonebot_plugin_annual_report.letter.fetch_json", side_effect=fake_fetch_json):
        bundle = await get_or_generate_report(uid, 2026, force_refresh=True)

    assert bundle.payload["meta"]["is_registered"] is True
    assert bundle.payload["meta"]["letter_eligible"] is False
    assert bundle.keyword["keyword"] == "初绽星光"
    assert bundle.keyword["identify"] == "AnnualReport - Keyword"
    assert bundle.letter is None
    # 关键断言：仅调用了关键词模型，绝未触发亲笔信模型调用
    assert seen_identifies == ["AnnualReport - Keyword"]

    html_private = await render_annual_report_html(bundle, "private")
    assert "初绽星光" in html_private
    assert "邀请明信片" in html_private
    assert "来自 Moonlark 的 2026 年度亲笔信" not in html_private


async def test_tier2_plus_gets_separate_identifies_and_strict_privacy_isolation() -> None:
    from nonebot_plugin_annual_report.baseline import capture_annual_baselines
    from nonebot_plugin_annual_report.letter import AnnualKeywordOutput, AnnualLetterOutput
    from nonebot_plugin_annual_report.renderer import render_annual_report_html
    from nonebot_plugin_annual_report.service import get_or_generate_report
    from nonebot_plugin_chat.models import (
        BlogPost,
        ChatContextMessage,
        DiaryPost,
        FavorJudgeRecord,
        Note,
        ProactiveChatRecord,
        RuaData,
        SessionEvent,
    )
    from nonebot_plugin_chat.utils.daily_stats import (
        record_bot_chat_reply,
        record_chat_rua,
        record_chat_tool_call,
        record_user_chat_message,
    )
    from nonebot_plugin_command_stats.models import CommandUsage
    from nonebot_plugin_jrrp.models import LuckTrend
    from nonebot_plugin_larkutils.models import MainAccountMapping
    from nonebot_plugin_orm import get_session
    from nonebot_plugin_sign.models import SignData

    uid = "ar_soulmate_002"
    sub_uid = "qq_openid_sub_002"
    await _seed_user(
        uid,
        nickname="星辰猫奴",
        fav=0.35,
        register_time=datetime(2025, 3, 14, 21, 30),  # ruff: ignore[call-datetime-without-tzinfo]
    )

    # 先冻结 2025 基线，再增加 2026 指标以验证 YoY 同比增量
    await capture_annual_baselines(2025)
    await _seed_user(
        uid,
        nickname="星辰猫奴",
        fav=0.42,
        register_time=datetime(2025, 3, 14, 21, 30),  # ruff: ignore[call-datetime-without-tzinfo]
    )

    async with get_session() as session:
        await session.merge(MainAccountMapping(user_id=sub_uid, main_account=uid))
        await session.merge(RuaData(user_id=uid, action_id=6, count=42))
        await session.merge(SignData(user_id=uid, sign_days=18, total_sign_count=120, auto_count=5))
        session.add(
            ProactiveChatRecord(
                user_id=uid,
                nickname="星辰猫奴",
                content="PRIVATE_PROACTIVE_SECRET_TEXT",
                sent_at=datetime(2026, 6, 15, 22, 10),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        session.add(
            FavorJudgeRecord(
                user_id=uid,
                session_id=f"qq_{uid}",
                nickname="星辰猫奴",
                message="PRIVATE_HEARTBEAT_MESSAGE_SECRET",
                message_key="k1",
                score=2,
                delta=0.0002,
                confidence=0.95,
                reason="PRIVATE_HEARTBEAT_REASON_SECRET",
                created_at=datetime(2026, 11, 10, 2, 18),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        session.add(
            SessionEvent(
                session_id=f"qq_{sub_uid}",
                date="2026-10-18",
                content=json.dumps({"topics": ["PRIVATE_TOPIC_SECRET", "二次元"], "events": ["深夜聊了很久"]}),
                created_at=datetime(2026, 10, 18, 1, 20),  # ruff: ignore[call-datetime-without-tzinfo]
                block_id=1,
            ),
        )
        session.add(
            Note(
                context_id=f"qq_{uid}",
                content="PRIVATE_NOTE_SECRET_CONFESSION",
                keywords="秘密",
                type="user",
                subject="星辰猫奴",
                private=True,
                created_time=datetime(2026, 11, 1, 12, 0).timestamp(),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        session.add(
            DiaryPost(
                content="今天和星辰猫奴一起聊到很晚，特别开心喵！",
                keywords="星辰猫奴",
                created_at=datetime(2026, 11, 11, 2, 0),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        session.add(
            BlogPost(
                title="月光小记",
                content="谢谢星辰猫奴一直陪着咱。",
                create_at=datetime(2026, 11, 12, 2, 0),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        # 子账号的指令也应被合并到主账号年度报告
        session.add(
            CommandUsage(
                command="jrrp",
                user_id=sub_uid,
                group_id="g1",
                used_at=datetime(2026, 8, 8, 9, 0),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        session.add(
            LuckTrend(user_id=uid, record_date=date(2026, 8, 8), luck_value=100, reroll_count=2),
        )
        session.add(
            LuckTrend(user_id=uid, record_date=date(2026, 8, 9), luck_value=12, reroll_count=1),
        )
        # 同一条私聊消息同时存在于旧 ChatContextMessage：验证新埋点开始后不再重复计入时段
        session.add(
            ChatContextMessage(
                session_id=f"qq_{uid}",
                context_index=1,
                index=1,
                block_id=0,
                role="user",
                sub_type="message",
                timestamp=datetime(2026, 12, 20, 23, 30),  # ruff: ignore[call-datetime-without-tzinfo]
                content="same private message",
                data=None,
            ),
        )
        await session.commit()

    # 写入 2027 长期埋点表 ChatUserDailyStat 并验证读取
    when = datetime(2026, 12, 20, 23, 30)  # ruff: ignore[call-datetime-without-tzinfo]
    await record_user_chat_message(uid, is_private=True, char_count=25, mentioned=True, when=when)
    await record_bot_chat_reply(uid, is_private=True, when=when)
    await record_chat_tool_call(uid, "draw_tarot", is_private=True, when=when)
    await record_chat_rua(uid, is_private=True, when=when)

    seen_calls: list[tuple[str, str]] = []

    async def fake_fetch_json(messages: list[dict], response_format: type, **kwargs: object) -> object:
        identify = str(kwargs.get("identify", ""))
        seen_calls.append((identify, response_format.__name__))
        if response_format is AnnualKeywordOutput:
            return AnnualKeywordOutput(keyword="月下知音", subtitle="这一年的心跳与晚风都在月光下相逢。")
        assert response_format is AnnualLetterOutput
        # 验证亲笔信 Prompt 包含完整好感度与人设设定（不克制）
        sys_text = str(messages[0]["content"])
        assert "灵魂耦合" in sys_text
        assert "完全释放真实人设" in sys_text
        return AnnualLetterOutput(
            private_letter="PRIVATE_LETTER_BODY_ONLY_IN_DM_喵～",
            public_quote="PUBLIC_QUOTE_SAFE_FOR_GROUP_喵！",
            new_year_wish="2027 年也要天天贴贴喵～",
        )

    with patch("nonebot_plugin_annual_report.letter.fetch_json", side_effect=fake_fetch_json):
        bundle = await get_or_generate_report(uid, 2026, force_refresh=True)
        # 第二次调用必须命中缓存，不重复调用 LLM
        cached_bundle = await get_or_generate_report(uid, 2026, force_refresh=False)

    assert cached_bundle.from_cache is True
    assert seen_calls == [
        ("AnnualReport - Keyword", "AnnualKeywordOutput"),
        ("AnnualReport - Letter", "AnnualLetterOutput"),
    ]
    assert bundle.keyword["identify"] != bundle.letter["identify"]
    assert bundle.payload["public"]["commands"]["total_calls"] == 1
    assert bundle.payload["public"]["chat"]["daily_stat_msg_count"] == 1
    assert bundle.payload["public"]["chat"]["daily_stat_bot_replies"] == 1
    # 23 点只有新埋点的 1 条私聊消息 + 1 次 rua；旧 ChatContextMessage 不再重复计数
    assert bundle.payload["public"]["clock"]["hourly_counts"][23] == 2
    assert bundle.payload["public"]["chat"]["diary_mentions"] == 1
    assert bundle.payload["public"]["chat"]["blog_mentions"] == 1
    assert bundle.payload["public"]["yoy"]["fav_delta_display"] == 70

    # 严格隐私隔离校验：群聊 public 版与 card 版绝不能出现任何私密原文或 private_letter
    html_public = await render_annual_report_html(bundle, "public")
    html_card = await render_annual_report_html(bundle, "card")
    html_private = await render_annual_report_html(bundle, "private")

    for forbidden in (
        "PRIVATE_PROACTIVE_SECRET_TEXT",
        "PRIVATE_HEARTBEAT_MESSAGE_SECRET",
        "PRIVATE_HEARTBEAT_REASON_SECRET",
        "PRIVATE_TOPIC_SECRET",
        "PRIVATE_NOTE_SECRET_CONFESSION",
        "PRIVATE_LETTER_BODY_ONLY_IN_DM",
    ):
        assert forbidden not in html_public, f"公开版泄露了私密字段: {forbidden}"
        assert forbidden not in html_card, f"名片版泄露了私密字段: {forbidden}"

    assert "PUBLIC_QUOTE_SAFE_FOR_GROUP" in html_public
    assert "PUBLIC_QUOTE_SAFE_FOR_GROUP" in html_card

    # 新年小约定可能含私聊细节，只能在私密版展示
    assert "2027 年也要天天贴贴喵～" not in html_public
    assert "2027 年也要天天贴贴喵～" not in html_card

    # 私密版必须完整展示记忆板与亲笔信
    assert "PRIVATE_LETTER_BODY_ONLY_IN_DM" in html_private
    assert "PRIVATE_HEARTBEAT_MESSAGE_SECRET" in html_private
    assert "PRIVATE_PROACTIVE_SECRET_TEXT" in html_private
    assert "PRIVATE_NOTE_SECRET_CONFESSION" in html_private
    assert "PRIVATE_TOPIC_SECRET" in html_private
    assert "2027 年也要天天贴贴喵～" in html_private


async def test_group_private_subcommand_is_blocked() -> None:
    from nonebot_plugin_annual_report.matchers import _handle_private

    class _StopError(Exception):
        pass

    finished_keys: list[str] = []

    async def fake_finish(key: str, *_args: object, **_kwargs: object) -> None:
        finished_keys.append(key)
        raise _StopError

    with patch("nonebot_plugin_annual_report.matchers.lang.finish", side_effect=fake_finish):
        with pytest.raises(_StopError):
            await _handle_private(
                bot=object(),  # type: ignore[arg-type]
                event=object(),  # type: ignore[arg-type]
                matcher=object(),  # type: ignore[arg-type]
                year=2026,
                user_id="ar_soulmate_002",
                is_private=False,
            )

    assert finished_keys == ["report.private_only_in_dm"]


async def test_keyword_normalization_and_master_persona() -> None:
    from nonebot_plugin_annual_report.letter import normalize_four_char_keyword
    from nonebot_plugin_annual_report.persona import assign_persona

    assert normalize_four_char_keyword("「月下知音！」") == "月下知音"
    assert normalize_four_char_keyword("abc", fallback="星光同行") == "星光同行"

    persona = assign_persona(
        {
            "public": {
                "bond": {"is_master": True, "fav_display": 926, "fav_level_key": "cyber_partner"},
                "chat": {},
                "commands": {},
                "community": {},
                "luck": {},
                "economy": {},
                "clock": {},
            },
        },
        "L3",
    )
    assert persona["code"] == "beloved_master"
    assert "唯一的主人" in persona["sub_tags"]


async def test_note_memories_are_owned_by_session_and_master_by_id() -> None:
    from nonebot_plugin_annual_report.collector import collect_annual_report_data
    from nonebot_plugin_chat.models import Note
    from nonebot_plugin_orm import get_session

    victim = "ar_victim_note_101"
    attacker = "ar_attacker_note_102"
    fake_master = "ar_fake_master_103"
    shared_nickname = "同名受害者"
    await _seed_user(
        victim, nickname=shared_nickname, fav=0.2, register_time=datetime(2026, 1, 1, 12, 0)
    )  # ruff: ignore[call-datetime-without-tzinfo]
    await _seed_user(
        attacker, nickname=shared_nickname, fav=0.2, register_time=datetime(2026, 1, 1, 12, 0)
    )  # ruff: ignore[call-datetime-without-tzinfo]
    await _seed_user(
        fake_master, nickname="XiaoDeng3386", fav=0.2, register_time=datetime(2026, 1, 1, 12, 0)
    )  # ruff: ignore[call-datetime-without-tzinfo]

    created_time = datetime(2026, 5, 1, 12, 0).timestamp()  # ruff: ignore[call-datetime-without-tzinfo]
    async with get_session() as session:
        session.add(
            Note(
                context_id=f"qq_{victim}",
                content="VICTIM_OWNED_PRIVATE_NOTE",
                keywords="秘密",
                type="user",
                subject=shared_nickname,
                private=True,
                created_time=created_time,
            ),
        )
        session.add(
            Note(
                context_id=f"qq_{victim}",
                content="VICTIM_OWNED_PUBLIC_NOTE",
                keywords="日常",
                type="user",
                subject=shared_nickname,
                private=False,
                created_time=created_time,
            ),
        )
        await session.commit()

    attacker_report = await collect_annual_report_data(attacker, 2026)
    attacker_private = attacker_report["private"]["chat"]["memories"]
    attacker_public = attacker_report["public"]["chat"]["public_memories"]
    assert "VICTIM_OWNED_PRIVATE_NOTE" not in attacker_private
    assert "VICTIM_OWNED_PUBLIC_NOTE" not in attacker_private
    assert "VICTIM_OWNED_PRIVATE_NOTE" not in attacker_public
    assert "VICTIM_OWNED_PUBLIC_NOTE" not in attacker_public

    victim_report = await collect_annual_report_data(victim, 2026)
    assert "VICTIM_OWNED_PRIVATE_NOTE" in victim_report["private"]["chat"]["memories"]
    assert "VICTIM_OWNED_PUBLIC_NOTE" in victim_report["public"]["chat"]["public_memories"]

    fake_master_report = await collect_annual_report_data(fake_master, 2026)
    assert fake_master_report["public"]["bond"]["is_master"] is False


async def test_cached_report_expires_in_progress_snapshot() -> None:
    from nonebot_plugin_annual_report.config import ANNUAL_REPORT_SCHEMA_VERSION
    from nonebot_plugin_annual_report.models import AnnualReportSnapshot
    from nonebot_plugin_annual_report.service import get_cached_report
    from nonebot_plugin_orm import get_session

    uid = "ar_cache_104"
    year = 2025
    async with get_session() as session:
        await session.merge(
            AnnualReportSnapshot(
                user_id=uid,
                year=year,
                schema_version=ANNUAL_REPORT_SCHEMA_VERSION,
                data_tier="L0",
                payload_json="{}",
                keyword_json="{}",
                letter_json=None,
                claimed_reward=False,
                generated_at=datetime(2025, 12, 30, 12, 0),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        await session.commit()

    # 年度尚未结束时生成的快照，跨年后必须失效并重新生成最终版
    assert await get_cached_report(uid, year) is None

    async with get_session() as session:
        await session.merge(
            AnnualReportSnapshot(
                user_id=uid,
                year=year,
                schema_version=ANNUAL_REPORT_SCHEMA_VERSION,
                data_tier="L0",
                payload_json="{}",
                keyword_json="{}",
                letter_json=None,
                claimed_reward=False,
                generated_at=datetime(2026, 1, 1, 0, 10),  # ruff: ignore[call-datetime-without-tzinfo]
            ),
        )
        await session.commit()

    assert await get_cached_report(uid, year) is not None


async def test_annual_baseline_is_frozen_once() -> None:
    from nonebot_plugin_annual_report.baseline import capture_annual_baselines
    from nonebot_plugin_annual_report.models import AnnualUserBaseline
    from nonebot_plugin_orm import get_session

    uid = "ar_baseline_105"
    year = 2024
    await _seed_user(
        uid, nickname="基线用户", fav=0.1, register_time=datetime(2023, 1, 1, 12, 0), vimcoin=100.0
    )  # ruff: ignore[call-datetime-without-tzinfo]
    await capture_annual_baselines(year)
    await _seed_user(
        uid, nickname="基线用户", fav=0.1, register_time=datetime(2023, 1, 1, 12, 0), vimcoin=999.0
    )  # ruff: ignore[call-datetime-without-tzinfo]
    written = await capture_annual_baselines(year)
    assert written == 0
    async with get_session() as session:
        row = await session.get(AnnualUserBaseline, {"user_id": uid, "year": year})
        assert row is not None
        assert row.vimcoin == 100.0
