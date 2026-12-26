"""LarkLang 占位符风格不匹配时的回退行为。

yaml 里写成命名占位符（如 `{shares}`）而调用方按位置传参时，`.format()` 会抛 KeyError；
异常若冒泡会被 nonebot 吞掉，表现为整条指令静默无响应（2026-12 的 `trade buy all`
受限额截断时即如此）。get_text 应与 IndexError 一样回退到原文。
"""

import pytest


@pytest.mark.asyncio
async def test_named_placeholder_with_positional_args_falls_back():
    from nonebot_plugin_larklang.__main__ import get_text, load_languages

    await load_languages()

    text = get_text("zh_hans", "trade", "buy.note_daily", 10)
    assert "{shares}" in text


@pytest.mark.asyncio
async def test_named_placeholder_with_keyword_args_is_filled():
    from nonebot_plugin_larklang.__main__ import get_text, load_languages

    await load_languages()

    text = get_text("zh_hans", "trade", "buy.note_daily", shares=10)
    assert text == "受每日买入限额限制，实际只买入了 10 股。"
