from fastapi import FastAPI, Request
from typing import cast
from nonebot import get_app
from nonebot_plugin_larkutils.command import get_command_prefix

app = cast("FastAPI", get_app())


@app.get("/api/prefix")
async def _(request: Request) -> dict:
    return {"prefix": get_command_prefix()}
