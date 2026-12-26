"""一次性网页登录验证码与 POST /api/login/code 单元测试。"""

import asyncio
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from starlette.requests import Request


def _http_request(path: str, headers: dict[str, str] | None = None) -> Request:
    raw_headers = [(key.lower().encode(), value.encode()) for key, value in (headers or {}).items()]
    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "root_path": "",
            "headers": raw_headers,
            "client": ("127.0.0.1", 12345),
            "server": ("testserver", 80),
        },
    )


async def _make_session_factory() -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    from nonebot_plugin_larkuid.models import SessionData

    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(SessionData.__table__.create)
    return engine, async_sessionmaker(engine, expire_on_commit=False)


@pytest.mark.asyncio
async def test_create_and_consume_one_click_code_is_single_use() -> None:
    from nonebot_plugin_larkuid.one_click import consume_one_click_code, create_one_click_code

    code = await create_one_click_code("user-1", ttl_seconds=60)
    assert code
    assert await consume_one_click_code(f" {code} ") == "user-1"
    assert await consume_one_click_code(code) is None
    assert await consume_one_click_code("   ") is None


@pytest.mark.asyncio
async def test_one_click_code_expires_after_ttl(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_larkuid import one_click

    current_time = 1000.0
    monkeypatch.setattr(one_click.time, "monotonic", lambda: current_time)

    code = await one_click.create_one_click_code("user-ttl", ttl_seconds=10)
    current_time = 1010.0

    assert await one_click.consume_one_click_code(code) is None


@pytest.mark.asyncio
async def test_one_click_code_concurrent_consume_only_succeeds_once() -> None:
    from nonebot_plugin_larkuid.one_click import consume_one_click_code, create_one_click_code

    code = await create_one_click_code("user-concurrent", ttl_seconds=60)
    results = await asyncio.gather(
        consume_one_click_code(code),
        consume_one_click_code(code),
    )
    assert results.count("user-concurrent") == 1
    assert results.count(None) == 1


@pytest.mark.asyncio
async def test_login_with_one_click_code_endpoint_creates_activated_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_larkuid.one_click import create_one_click_code
    from nonebot_plugin_larkuid.session import authenticate
    from nonebot_plugin_larkuid.web import login as login_web

    engine, factory = await _make_session_factory()
    monkeypatch.setattr(login_web.config, "command_start", ["/"])

    code = await create_one_click_code("user-web-1", ttl_seconds=60)
    login_req = _http_request("/api/login/code", {"User-Agent": "Mozilla/5.0 TestBrowser"})

    with patch("nonebot_plugin_larkuid.session.get_session", side_effect=lambda **_: factory()):
        result = await login_web.login_with_one_click_code(
            login_req,
            login_web.OneClickLoginRequest(code=code),
            None,
        )
        assert result["user_id"] == "user-web-1"
        assert result["command_prefix"] == "/"
        assert result["session_id"]

        auth_req = _http_request(
            "/api/trade/market",
            {
                "User-Agent": "Mozilla/5.0 TestBrowser",
                "Authorization": f"Bearer {result['session_id']}",
            },
        )
        context = await authenticate(auth_req)
        assert context.user_id == "user-web-1"
        assert context.pending is False

        with pytest.raises(HTTPException) as error:
            await login_web.login_with_one_click_code(
                login_req,
                login_web.OneClickLoginRequest(code=code),
                None,
            )
        assert error.value.status_code == 400

    await engine.dispose()
