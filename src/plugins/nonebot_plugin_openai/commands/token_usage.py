"""``/token-usage``：按 identify 展示 OpenAI token 使用统计（仅 superuser 可用）。"""

from typing import Any

from nonebot import logger
from nonebot.adapters import Bot, Event
from nonebot.adapters.qq import Bot as QQBot
from nonebot_plugin_alconna import Alconna, UniMessage, on_alconna
from nonebot_plugin_larkutils import get_user_id, is_user_superuser
from nonebot_plugin_larkutils.escape import escape_markdown
from nonebot_plugin_render import render_template

from ..lang import lang
from ..utils.usage import IdentifyUsage, WindowUsage, get_identify_usage

# QQ markdown 消息长度上限通常按 4000 字符处理，留出余量后按 3800 分片
MAX_MARKDOWN_LENGTH = 3800

token_usage_cmd = on_alconna(Alconna("token-usage"))


def _format_usage_row(identify: str, usage: WindowUsage, unavailable: str) -> list[str]:
    cache_hit_rate = usage.cache_hit_rate
    cache_text = unavailable if cache_hit_rate is None else f"{cache_hit_rate:.1f}%"
    return [
        identify,
        f"{usage.requests:,}",
        f"{usage.prompt_tokens:,}",
        f"{usage.completion_tokens:,}",
        cache_text,
    ]


async def build_usage_view(user_id: str, usages: list[IdentifyUsage]) -> dict[str, Any]:
    """把聚合结果转成同时供 markdown 与渲染模板使用的展示数据。"""
    unavailable = await lang.text("token_usage.unavailable", user_id)
    total_label = await lang.text("token_usage.total", user_id)
    headers = [
        await lang.text("token_usage.columns.identify", user_id),
        await lang.text("token_usage.columns.requests", user_id),
        await lang.text("token_usage.columns.input_tokens", user_id),
        await lang.text("token_usage.columns.output_tokens", user_id),
        await lang.text("token_usage.columns.cache_rate", user_id),
    ]
    windows = []
    for window_key, attribute in (
        ("token_usage.window_24h", "last_24h"),
        ("token_usage.window_7d", "last_7d"),
    ):
        rows: list[list[str]] = []
        total = WindowUsage()
        for usage in usages:
            current: WindowUsage = getattr(usage, attribute)
            rows.append(_format_usage_row(usage.identify, current, unavailable))
            total = total.add(current)
        windows.append(
            {
                "title": await lang.text(window_key, user_id),
                "rows": rows,
                "total": _format_usage_row(total_label, total, unavailable),
            },
        )
    return {
        "title": await lang.text("token_usage.title", user_id),
        "headers": headers,
        "windows": windows,
        "empty": await lang.text("token_usage.no_data", user_id),
        "continued": await lang.text("token_usage.continued", user_id),
        "has_data": bool(usages),
    }


def _table_row(cells: list[str], escape_first: bool = False) -> str:
    cells = list(cells)
    if escape_first:
        # identify 可能来自插件/函数名，转义 markdown 特殊字符并避免换行破坏表格
        cells[0] = escape_markdown(cells[0].replace("\r", " ").replace("\n", " "))
    return "| " + " | ".join(cells) + " |"


def _render_markdown_chunk(
    heading: str,
    header_lines: list[str],
    rows: list[str],
    footer: str | None,
) -> str:
    lines = [heading, "", *header_lines, *rows]
    if footer is not None:
        lines.append(footer)
    return "\n".join(lines)


def build_usage_markdown_messages(view: dict[str, Any], max_length: int = MAX_MARKDOWN_LENGTH) -> list[str]:
    """生成 QQ 官方使用的 markdown 表格；单个表格过长时按行拆成多条消息。"""
    title = f"## {escape_markdown(view['title'])}"
    if not view["has_data"]:
        return [f"{title}\n\n{view['empty']}"]
    table_header = [
        _table_row(view["headers"]),
        "| " + " | ".join(["---"] * len(view["headers"])) + " |",
    ]
    messages: list[str] = []
    for window in view["windows"]:
        rows = [_table_row(row, escape_first=True) for row in window["rows"]]
        total_line = _table_row(window["total"])
        window_heading = f"### {escape_markdown(window['title'])}"
        heading_first = f"{title}\n\n{window_heading}" if not messages else window_heading
        heading_continued = f"### {escape_markdown(window['title'])}{escape_markdown(view['continued'])}"
        groups: list[list[str]] = []
        current: list[str] = []
        current_heading = heading_first
        for row in rows:
            candidate = [*current, row]
            candidate_text = _render_markdown_chunk(current_heading, table_header, candidate, total_line)
            if current and len(candidate_text) > max_length:
                groups.append(current)
                current = [row]
                current_heading = heading_continued
            else:
                current = candidate
        if current or not groups:
            groups.append(current)
        for index, group in enumerate(groups):
            heading = heading_first if index == 0 else heading_continued
            footer = total_line if index == len(groups) - 1 else None
            messages.append(_render_markdown_chunk(heading, table_header, group, footer))
    return messages


async def send_usage_report(bot: Bot, event: Event, user_id: str, view: dict[str, Any]) -> None:
    if isinstance(bot, QQBot):
        for markdown in build_usage_markdown_messages(view):
            await UniMessage().style(markdown, "markdown").send(target=event, bot=bot)
        return
    try:
        image = await render_template(
            "openai_token_usage.html.jinja",
            view["title"],
            user_id,
            {"view": view},
            viewport={"width": 800, "height": 10},
        )
    except Exception as error:
        logger.exception(f"[OpenAI] 渲染 token 使用统计图片失败：{error}")
        # 渲染失败时至少把数据发出去，避免整条指令静默无响应
        await UniMessage().text("\n\n".join(build_usage_markdown_messages(view))).send(target=event, bot=bot)
        return
    await UniMessage().image(raw=image).send(target=event, bot=bot)


@token_usage_cmd.handle()
async def handle_token_usage(
    bot: Bot,
    event: Event,
    is_superuser: bool = is_user_superuser(),
    user_id: str = get_user_id(),
) -> None:
    if not is_superuser:
        await lang.finish("token_usage.no_permission", user_id)
    usages = await get_identify_usage()
    view = await build_usage_view(user_id, usages)
    await send_usage_report(bot, event, user_id, view)
    await token_usage_cmd.finish()
