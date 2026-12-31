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

"""年度报告 Web API（供后续 moonlark-frontend 沉浸式 H5 直接复用，严格使用 LarkUID 鉴权）。"""

from typing import Any, Literal, cast

from fastapi import FastAPI, HTTPException, Query, Response, status
from nonebot import get_app
from nonebot_plugin_larkuid.session import get_user_data
from nonebot_plugin_larkuser.user.base import MoonlarkUser

from .collector import UserNotRegisteredError
from .config import max_supported_report_year
from .matchers import MIN_REPORT_YEAR
from .renderer import render_annual_report_image
from .service import claim_annual_reward, get_or_generate_report

app = cast("FastAPI", get_app())


@app.get("/api/annual-report/{year}")
async def get_my_annual_report(
    year: int,
    user_data: MoonlarkUser = get_user_data(),
) -> dict[str, Any]:
    if not (MIN_REPORT_YEAR <= year <= max_supported_report_year()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid year")
    if not user_data.is_registered():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user not registered")

    try:
        bundle = await get_or_generate_report(user_data.user_id, year)
    except UserNotRegisteredError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user not registered") from e

    return {
        "user_id": bundle.user_id,
        "year": bundle.year,
        "schema_version": bundle.schema_version,
        "data_tier": bundle.data_tier,
        "payload": bundle.payload,
        "keyword": bundle.keyword,
        "letter": bundle.letter,
        "claimed_reward": bundle.claimed_reward,
        "generated_at": bundle.generated_at.isoformat(),
    }


@app.get("/api/annual-report/{year}/image")
async def get_my_annual_report_image(
    year: int,
    mode: Literal["public", "private", "card"] = Query(default="card"),
    user_data: MoonlarkUser = get_user_data(),
) -> Response:
    if not (MIN_REPORT_YEAR <= year <= max_supported_report_year()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid year")
    if not user_data.is_registered():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user not registered")

    try:
        bundle = await get_or_generate_report(user_data.user_id, year)
    except UserNotRegisteredError as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user not registered") from e

    img_bytes = await render_annual_report_image(bundle, mode)
    return Response(
        content=img_bytes,
        media_type="image/webp",
        headers={
            "Content-Disposition": f'inline; filename="moonlark-{year}-{mode}.webp"',
            "Cache-Control": "private, max-age=300",
        },
    )


@app.post("/api/annual-report/{year}/claim")
async def claim_my_annual_report_reward(
    year: int,
    user_data: MoonlarkUser = get_user_data(),
) -> dict[str, Any]:
    if not (MIN_REPORT_YEAR <= year <= max_supported_report_year()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="invalid year")
    if not user_data.is_registered():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="user not registered")

    claimed = await claim_annual_reward(user_data.user_id, year)
    return {"claimed": claimed}
