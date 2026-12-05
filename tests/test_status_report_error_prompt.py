"""命令处理失败提示（错误卡片）的回归测试。

背景：``nonebot_plugin_status_report/__init__.py`` 过去依靠
``from .__main__ import report_openai_history`` 顺带导入 ``__main__.py``。b0a7128d
删除 OpenAI 请求记录功能时把这行一并删掉，``__main__.py`` 从此再没有导入方，而它是在
导入时注册 ``run_preprocessor`` / ``run_postprocessor``（指令统计、异常记录，以及标题为
「处理请求时发生了意外错误」的错误卡片）和 ``/admin/status`` 路由的。结果是所有指令
抛异常后用户都收不到任何提示——响应器把异常吞掉，错误卡片却从未注册。

这里锁定 ``__main__`` 被导入后的两个可观测副作用：错误处理器的注册与 ``/admin/status``
路由的存在。只要 ``__init__.py`` 再次漏掉对 ``__main__`` 的导入，这两条都会失败。
"""

from __future__ import annotations


def test_status_report_main_registers_error_handlers_and_routes() -> None:
    import nonebot
    from nonebot.message import _run_postprocessors

    postprocessor_modules = {
        getattr(getattr(dependent, "call", None), "__module__", None) for dependent in _run_postprocessors
    }
    assert "nonebot_plugin_status_report.__main__" in postprocessor_modules

    route_paths = {getattr(route, "path", "") for route in nonebot.get_app().routes}
    assert "/admin/status" in route_paths
