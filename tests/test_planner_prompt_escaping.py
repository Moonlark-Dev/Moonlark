"""Planner 提示词上下文回归测试。

Planner 的计划 JSON、事件摘要与备忘录是给模型看的原始上下文，必须原样进入提示词；
Jinja2 模板的自动转义曾把双引号等字符变成 ``&#34;``，导致模型看到的是 HTML 实体。
"""

import json

import pytest


@pytest.mark.asyncio
async def test_planner_afternoon_context_is_not_html_escaped() -> None:
    from nonebot_plugin_openai.utils.message import get_message_text

    plan = json.dumps(
        [{"period": "上午", "content": "叫主人起床，群里围观梗，整理表情包喵"}],
        ensure_ascii=False,
        indent=2,
    )
    events = '群友说："今天好热" & <hi>'
    notes = '备忘："记得带伞"'

    text = await get_message_text(
        "planner_afternoon/user.md.jinja",
        weekday="星期六",
        weather="晴，22℃~31℃",
        plan=plan,
        events=events,
        notes=notes,
    )

    assert plan in text
    assert events in text
    assert notes in text
    assert "&#34;" not in text
    assert "&amp;" not in text
    assert "&lt;" not in text


@pytest.mark.asyncio
async def test_planner_morning_context_is_not_html_escaped() -> None:
    from nonebot_plugin_openai.utils.message import get_message_text

    events = '群友说："早上好"'
    notes = '备忘："今天是周六"'

    text = await get_message_text(
        "planner_morning/user.md.jinja",
        weekday="星期六",
        weather=None,
        events=events,
        notes=notes,
    )

    assert events in text
    assert notes in text
    assert "&#34;" not in text
