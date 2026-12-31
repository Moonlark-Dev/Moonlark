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

"""年度报告指令处理器（支持群聊脱敏分享版、私聊完整版、9:16 荣誉名片与超管管理命令）。"""

from typing import Any

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq import Bot as QQBot
from nonebot.matcher import Matcher
from nonebot_plugin_alconna import Alconna, Args, Arparma, Button, Option, Subcommand, UniMessage, on_alconna
from nonebot_plugin_larkuser import get_user
from nonebot_plugin_larkutils import create_image_markdown, get_user_id, is_user_superuser
from nonebot_plugin_larkutils.command import get_command_prefix
from nonebot_plugin_larkutils.user import is_private_message

from .baseline import capture_annual_baselines
from .collector import UserNotRegisteredError
from .config import config, max_supported_report_year, resolve_target_year
from .lang import lang
from .renderer import RenderMode, render_annual_report_image
from .service import (
    AnnualReportBundle,
    claim_annual_reward,
    get_cached_report,
    get_or_generate_report,
    precompute_all_reports,
)

MIN_REPORT_YEAR = 2023
MAX_REPORT_YEAR = 2100

annual_alc = Alconna(
    "annual",
    Args["year?", int],
    Subcommand("card", Args["year?", int]),
    Subcommand("private", Args["year?", int]),
    Subcommand("refresh", Args["year?", int]["target_user_id?", str]),
    Subcommand("precompute", Args["year?", int], Option("--force|-f")),
    Subcommand("snapshot", Args["year?", int]),
)
annual_matcher = on_alconna(annual_alc, aliases={"年度报告", "年报"})


def _validate_year(year: int | None) -> int | None:
    target = resolve_target_year(year)
    if not (MIN_REPORT_YEAR <= target <= min(MAX_REPORT_YEAR, max_supported_report_year())):
        return None
    return target


async def _ensure_registered(user_id: str) -> None:
    user = await get_user(user_id)
    if not user.is_registered():
        await lang.finish("report.not_registered", user_id)


async def _send_report_image(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    user_id: str,
    bundle: AnnualReportBundle,
    mode: RenderMode,
    image_bytes: bytes,
    *,
    is_private: bool,
    newly_claimed: bool,
) -> None:
    prefix = get_command_prefix()
    year = bundle.year
    reward_line = f"\n\n{await lang.text('report.reward_claimed', user_id, year=year)}" if newly_claimed else ""
    web_line = (
        f"\n{await lang.text('report.web_hint', user_id, url=config.annual_report_web_url.format(year=year))}"
        if config.annual_report_web_url
        else ""
    )

    if isinstance(bot, QQBot):
        img_md = await create_image_markdown(image_bytes, bot)
        header = await lang.text(
            f"report.caption.{mode}",
            user_id,
            year=year,
            keyword=bundle.keyword.get("keyword", ""),
        )
        content = f'<qqbot-at-user id="{event.get_user_id()}" />\n{header}\n{img_md}{reward_line}{web_line}'
        buttons: list[Button] = []
        if mode != "card":
            buttons.append(
                Button(
                    "enter",
                    await lang.text("buttons.card", user_id),
                    text=f"{prefix}annual card {year}",
                ),
            )
        if is_private and mode != "private":
            buttons.append(
                Button(
                    "enter",
                    await lang.text("buttons.private_full", user_id),
                    text=f"{prefix}annual private {year}",
                ),
            )
        elif not is_private and mode == "card":
            buttons.append(
                Button(
                    "enter",
                    await lang.text("buttons.public_full", user_id),
                    text=f"{prefix}annual {year}",
                ),
            )
        msg = UniMessage().style(content, "markdown")
        if buttons:
            msg = msg.keyboard(*buttons)
        await msg.send(target=event, bot=bot)
        await matcher.finish()

    # 非 QQ 官方适配器：直接发图 + 简短引导（避免按钮缺失）
    extra_hint = ""
    if not is_private and mode != "private":
        extra_hint = f"\n{await lang.text('report.private_dm_hint', user_id, prefix=prefix, year=year)}"
    caption = (
        f"{await lang.text(f'report.caption.{mode}', user_id, year=year, keyword=bundle.keyword.get('keyword', ''))}"
        f"{reward_line}{extra_hint}{web_line}"
    )
    await matcher.finish(
        UniMessage().text(caption).image(raw=image_bytes, name=f"moonlark_annual_{year}_{mode}.webp"),
        at_sender=not is_private,
    )


async def _handle_generate_and_send(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    user_id: str,
    year: int | None,
    mode: RenderMode,
    *,
    is_private: bool,
) -> None:
    target_year = _validate_year(year)
    if target_year is None:
        await lang.finish(
            "report.invalid_year",
            user_id,
            min_year=MIN_REPORT_YEAR,
            max_year=min(MAX_REPORT_YEAR, max_supported_report_year()),
        )

    await _ensure_registered(user_id)

    # 未命中缓存时先给一个温暖的等待提示，避免用户以为卡死
    if await get_cached_report(user_id, target_year) is None:
        await lang.send("report.generating", user_id, year=target_year)

    try:
        bundle = await get_or_generate_report(user_id, target_year)
    except UserNotRegisteredError:
        await lang.finish("report.not_registered", user_id)
    except Exception as e:
        logger.exception(f"[AnnualReport] 生成用户 {user_id} 的 {target_year} 年度报告失败: {e}")
        await lang.finish("report.generate_failed", user_id)

    try:
        image_bytes = await render_annual_report_image(bundle, mode)
    except Exception as e:
        logger.exception(f"[AnnualReport] 渲染用户 {user_id} 的 {target_year} ({mode}) 年度报告图片失败: {e}")
        await lang.finish("report.render_failed", user_id)

    newly_claimed = await claim_annual_reward(user_id, target_year)
    await _send_report_image(
        bot,
        event,
        matcher,
        user_id,
        bundle,
        mode,
        image_bytes,
        is_private=is_private,
        newly_claimed=newly_claimed,
    )


@annual_matcher.assign("card")
async def _handle_card(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    year: int | None = None,
    user_id: str = get_user_id(),
    is_private: bool = is_private_message(),
) -> None:
    await _handle_generate_and_send(bot, event, matcher, user_id, year, "card", is_private=is_private)


@annual_matcher.assign("private")
async def _handle_private(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    year: int | None = None,
    user_id: str = get_user_id(),
    is_private: bool = is_private_message(),
) -> None:
    if not is_private:
        prefix = get_command_prefix()
        await lang.finish("report.private_only_in_dm", user_id, prefix=prefix)
    await _handle_generate_and_send(bot, event, matcher, user_id, year, "private", is_private=True)


@annual_matcher.assign("refresh")
async def _handle_refresh(
    year: int | None = None,
    target_user_id: str | None = None,
    user_id: str = get_user_id(),
    is_superuser: bool = is_user_superuser(),
) -> None:
    if not is_superuser:
        await lang.finish("admin.no_permission", user_id)
    target_year = _validate_year(year)
    if target_year is None:
        await lang.finish(
            "report.invalid_year",
            user_id,
            min_year=MIN_REPORT_YEAR,
            max_year=min(MAX_REPORT_YEAR, max_supported_report_year()),
        )
    uid = target_user_id or user_id
    try:
        bundle = await get_or_generate_report(uid, target_year, force_refresh=True)
    except UserNotRegisteredError:
        await lang.finish("report.not_registered", user_id)
    await lang.finish(
        "admin.refresh_done",
        user_id,
        target_user_id=uid,
        year=target_year,
        keyword=bundle.keyword.get("keyword", ""),
        has_letter="是" if bundle.letter is not None else "否",
    )


@annual_matcher.assign("precompute")
async def _handle_precompute(
    arp: Arparma[Any],
    year: int | None = None,
    user_id: str = get_user_id(),
    is_superuser: bool = is_user_superuser(),
) -> None:
    if not is_superuser:
        await lang.finish("admin.no_permission", user_id)
    target_year = _validate_year(year)
    if target_year is None:
        await lang.finish(
            "report.invalid_year",
            user_id,
            min_year=MIN_REPORT_YEAR,
            max_year=min(MAX_REPORT_YEAR, max_supported_report_year()),
        )
    force = bool(arp.find("precompute.force"))
    await lang.send("admin.precompute_started", user_id, year=target_year)
    stats = await precompute_all_reports(target_year, force=force)
    await lang.finish(
        "admin.precompute_done",
        user_id,
        year=target_year,
        total=stats["total"],
        generated=stats["generated"],
        cached=stats["cached"],
        failed=stats["failed"],
    )


@annual_matcher.assign("snapshot")
async def _handle_snapshot(
    year: int | None = None,
    user_id: str = get_user_id(),
    is_superuser: bool = is_user_superuser(),
) -> None:
    if not is_superuser:
        await lang.finish("admin.no_permission", user_id)
    target_year = _validate_year(year)
    if target_year is None:
        await lang.finish(
            "report.invalid_year",
            user_id,
            min_year=MIN_REPORT_YEAR,
            max_year=min(MAX_REPORT_YEAR, max_supported_report_year()),
        )
    count = await capture_annual_baselines(target_year)
    await lang.finish("admin.snapshot_done", user_id, year=target_year, count=count)


@annual_matcher.assign("$main")
async def _handle_main(
    bot: Bot,
    event: Event,
    matcher: Matcher,
    year: int | None = None,
    user_id: str = get_user_id(),
    is_private: bool = is_private_message(),
) -> None:
    # 群聊默认发公开分享版，私聊默认发完整私密版
    mode: RenderMode = "private" if is_private else "public"
    await _handle_generate_and_send(bot, event, matcher, user_id, year, mode, is_private=is_private)
