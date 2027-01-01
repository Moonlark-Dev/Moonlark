"""chat 插件戳一戳冷却测试。

需求：同一会话在冷却窗口内多次被戳时，戳一戳触发响应的概率递减；不触发响应的事件
以 ``trigger_type=none`` 进入上下文。
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pytest import MonkeyPatch


def _make_processor():
    from nonebot_plugin_chat.core.processor import MessageProcessor

    processor = MessageProcessor.__new__(MessageProcessor)
    processor._recent_poke_timestamps = []  # noqa: SLF001
    processor.token_bucket = SimpleNamespace(add=lambda _: None)
    processor.session = SimpleNamespace(
        add_event=AsyncMock(),
        text=AsyncMock(side_effect=lambda key, *args: f"{key}:{args}"),
    )
    return processor


@pytest.fixture(autouse=True)
def _poke_cooldown_config(monkeypatch: MonkeyPatch):
    from nonebot_plugin_chat.config import config

    monkeypatch.setattr(config, "poke_cooldown_seconds", 60.0)
    monkeypatch.setattr(config, "poke_cooldown_decay", 0.5)


def test_poke_trigger_probability_decays_and_recovers():
    processor = _make_processor()

    assert processor.get_poke_trigger_probability(now=1000.0) == pytest.approx(1.0)
    processor.record_poke(now=1000.0)
    assert processor.get_poke_trigger_probability(now=1000.0) == pytest.approx(0.5)
    processor.record_poke(now=1000.0)
    assert processor.get_poke_trigger_probability(now=1000.0) == pytest.approx(0.25)

    # 超出冷却窗口后重新计数
    assert processor.get_poke_trigger_probability(now=1061.0) == pytest.approx(1.0)
    processor.record_poke(now=1061.0)
    assert processor.get_poke_trigger_probability(now=1061.0) == pytest.approx(0.5)


async def test_repeated_poke_to_bot_sets_none_trigger_type_when_not_triggered(monkeypatch: MonkeyPatch):
    from nonebot_plugin_chat.core import processor as processor_module

    processor = _make_processor()
    # 第二次被戳触发概率为 0.5，随机数 0.6 落在不触发区间
    monkeypatch.setattr(processor_module.random, "random", lambda: 0.6)

    await processor.handle_poke("小明", "Moonlark", to_me=True)
    await processor.handle_poke("小明", "Moonlark", to_me=True)

    modes = [call.args[1] for call in processor.session.add_event.await_args_list]
    assert modes == ["all", "none"]


async def test_poke_to_bot_retriggers_when_random_passes(monkeypatch: MonkeyPatch):
    from nonebot_plugin_chat.core import processor as processor_module

    processor = _make_processor()
    monkeypatch.setattr(processor_module.random, "random", lambda: 0.1)

    await processor.handle_poke("小明", "Moonlark", to_me=True)
    await processor.handle_poke("小明", "Moonlark", to_me=True)

    modes = [call.args[1] for call in processor.session.add_event.await_args_list]
    assert modes == ["all", "all"]


async def test_poke_cooldown_is_per_session():
    first = _make_processor()
    second = _make_processor()

    first.record_poke(now=1000.0)
    first.record_poke(now=1000.0)

    assert first.get_poke_trigger_probability(now=1000.0) == pytest.approx(0.25)
    assert second.get_poke_trigger_probability(now=1000.0) == pytest.approx(1.0)


async def test_poke_to_other_keeps_probability_mode_and_skips_cooldown():
    processor = _make_processor()

    await processor.handle_poke("小明", "小红", to_me=False)

    processor.session.add_event.assert_awaited_once()
    assert processor.session.add_event.await_args.args[1] == "probability"
    assert processor.get_poke_trigger_probability(now=1000.0) == pytest.approx(1.0)


async def test_poke_cooldown_can_be_disabled(monkeypatch: MonkeyPatch):
    from nonebot_plugin_chat.config import config
    from nonebot_plugin_chat.core import processor as processor_module

    monkeypatch.setattr(config, "poke_cooldown_seconds", 0.0)
    monkeypatch.setattr(processor_module.random, "random", lambda: 0.99)
    processor = _make_processor()

    await processor.handle_poke("小明", "Moonlark", to_me=True)
    await processor.handle_poke("小明", "Moonlark", to_me=True)

    modes = [call.args[1] for call in processor.session.add_event.await_args_list]
    assert modes == ["all", "all"]
