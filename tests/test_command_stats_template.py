"""指令排行模板的展示前缀应来自传入的 command_prefix，而不是写死的 /。"""

import pytest


@pytest.mark.asyncio
async def test_command_ranking_template_uses_command_prefix() -> None:
    from nonebot_plugin_render.render import render_template_to_text

    html = await render_template_to_text(
        "command_ranking.html.jinja",
        "指令排行",
        "footer",
        {
            "days": 7,
            "ranking": [
                {
                    "rank": 1,
                    "command": "help",
                    "count": 3,
                    "user_count": 2,
                    "user_detail": "2 人使用",
                },
            ],
            "stats": {"total_count": 3, "cmd_count": 1, "user_count": 2},
            "text": {
                "total_count": "总次数",
                "cmd_count": "指令数",
                "user_count": "用户数",
                "count_unit": "次",
            },
            "command_prefix": "#",
        },
        base="base/default.html.jinja",
    )

    assert '<span class="prefix">#</span>help' in html
    assert '<span class="prefix">/</span>help' not in html
