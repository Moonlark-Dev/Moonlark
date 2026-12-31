"""主动私聊决策：按决策上下文筛选 Note"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch


async def test_llm_decide_filters_notes_with_decision_context_without_system() -> None:
    """用不含 system 的决策上下文筛选笔记，再把筛选结果放入最终决策消息"""
    from nonebot_plugin_chat.core.ego import proactive_chat_ctrl as ctrl
    from nonebot_plugin_chat.core.ego.event_collector import event_collector
    from nonebot_plugin_chat.core.ego.proactive_chat_ctrl import ProactiveDecision

    rendered: list[dict[str, Any]] = []

    async def fake_get_messages(_prefix: str, **kwargs: Any):
        rendered.append(kwargs)
        return [
            {"role": "system", "content": "SYSTEM_PROMPT_MARKER"},
            {
                "role": "user",
                "content": (
                    f"计划 {kwargs['plan']}\n事件 {kwargs['events']}\n"
                    f"记录 {kwargs['recent_sends']}\n备忘录 {kwargs['notes']}"
                ),
            },
        ]

    get_notes = AsyncMock(return_value="筛选后的备忘录")
    fake_db_session = SimpleNamespace(
        execute=AsyncMock(return_value=SimpleNamespace(all=list)),
        scalars=AsyncMock(return_value=SimpleNamespace(all=list)),
    )
    session_cm = AsyncMock()
    session_cm.__aenter__.return_value = fake_db_session

    moonlark_main = SimpleNamespace(
        planner=SimpleNamespace(get_plan_text=lambda: "计划"),
        get_relevant_notes=get_notes,
    )
    controller = ctrl.ProactiveChatController(moonlark_main)  # type: ignore[arg-type]

    with (
        patch.object(event_collector, "flush_pending", AsyncMock(return_value=[])),
        patch.object(event_collector, "get_decision_cursor", lambda: None),
        patch.object(event_collector, "advance_decision_cursor", lambda: None),
        patch.object(event_collector, "get_events_summary_since", AsyncMock(return_value="事件摘要")),
        patch.object(ctrl, "get_messages", AsyncMock(side_effect=fake_get_messages)),
        patch.object(ctrl, "fetch_json", AsyncMock(return_value=ProactiveDecision(skip=True))),
        patch.object(ctrl, "get_session", return_value=session_cm),
        patch.object(controller, "_get_recent_sends", AsyncMock(return_value="发送记录")),
    ):
        decision = await controller._llm_decide({"u1": {"nickname": "小明", "fav": 0.5}})  # noqa: SLF001

    assert decision is not None
    assert decision.skip
    # 第一次渲染用于筛选（笔记为空），第二次才是真正发给决策的消息
    assert len(rendered) == 2
    assert rendered[0]["notes"] == ""
    assert rendered[1]["notes"] == "筛选后的备忘录"

    get_notes.assert_awaited_once()
    kwargs = get_notes.await_args.kwargs
    assert kwargs["candidate_nicknames"] == ["小明"]
    context_text = kwargs["context_text"]
    assert "SYSTEM_PROMPT_MARKER" not in context_text
    assert "计划 计划" in context_text
    assert "事件摘要" in context_text
    assert "发送记录" in context_text
