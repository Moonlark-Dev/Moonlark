from datetime import datetime, time
from typing import Literal, Optional, cast
from typing_extensions import TypedDict

from fastapi import FastAPI, HTTPException, status
from nonebot import get_app
from nonebot_plugin_larklang import LangHelper
from nonebot_plugin_larkuid.session import get_user_id
from nonebot_plugin_larkuser import MoonlarkUser, get_user
from nonebot_plugin_orm import get_session
from pydantic import BaseModel

from .config import config
from .market import (
    TZ,
    TradeError,
    ensure_market,
    execute_buy,
    execute_sell,
    get_holding,
    is_trading_time,
    load_daily_candles,
    load_recent_candles,
    market_lock,
    now_local,
    trading_day,
)
from .models import Holding

app = cast("FastAPI", get_app())
lang = LangHelper()


class TradeCandleResponse(TypedDict):
    time: int
    label: str
    day: str
    slot: Optional[int]
    open: float
    high: float
    low: float
    close: float
    volume: int


class TradeMarketInfoResponse(TypedDict):
    symbol: str
    name: str
    currency: str
    trading: bool
    price: float
    day_open: float
    prev_close: float
    change: float
    change_pct: float
    gap_pct: float
    day: Optional[str]
    daily_limit: int
    fee_rate: float
    server_time: int


class TradeAccountResponse(TypedDict):
    user_id: str
    nickname: str
    balance: float
    shares: int
    sellable: int
    frozen: int
    average_cost: float
    cost_basis: float
    profit: float
    profit_rate: float
    daily_bought: int
    daily_sold: int
    daily_buy_remaining: int
    daily_sell_remaining: int


class TradeMarketResponse(TypedDict):
    timeframe: Literal["5m", "1d"]
    market: TradeMarketInfoResponse
    candles: list[TradeCandleResponse]
    account: Optional[TradeAccountResponse]


class TradeOrderRequest(BaseModel):
    amount: str


class TradeOrderResponse(TypedDict):
    success: bool
    side: Literal["buy", "sell"]
    shares: int
    price: float
    gross: float
    fee: float
    amount: float
    impact: float
    new_price: float
    shares_after: int
    frozen_after: int
    sellable_after: int
    average_cost_after: float
    daily_bought: int
    daily_sold: int
    daily_limit: int
    balance_after: float
    capped_reason: Optional[Literal["daily", "float"]]
    message: str


def _build_account_info(user: MoonlarkUser, holding: Holding, price: float) -> TradeAccountResponse:
    sellable = max(0, holding.shares - holding.frozen_shares)
    average_cost = holding.cost_basis / holding.shares if holding.shares > 0 else 0.0
    profit = holding.shares * price - holding.cost_basis if holding.shares > 0 else 0.0
    profit_rate = (profit / holding.cost_basis * 100) if holding.shares > 0 and holding.cost_basis > 0 else 0.0
    return {
        "user_id": user.user_id,
        "nickname": user.get_nickname(),
        "balance": user.get_vimcoin(),
        "shares": holding.shares,
        "sellable": sellable,
        "frozen": holding.frozen_shares,
        "average_cost": average_cost,
        "cost_basis": holding.cost_basis,
        "profit": profit,
        "profit_rate": profit_rate,
        "daily_bought": holding.daily_bought,
        "daily_sold": holding.daily_sold,
        "daily_buy_remaining": max(0, config.trade_daily_limit - holding.daily_bought),
        "daily_sell_remaining": max(0, config.trade_daily_limit - holding.daily_sold),
    }


@app.get("/api/trade/market")
async def get_trade_market(
    timeframe: Literal["5m", "1d"] = "5m",
    limit: Optional[int] = None,
    user_id: str = get_user_id("-1"),
) -> TradeMarketResponse:
    default_limit = config.trade_chart_candles if timeframe == "5m" else config.trade_history_candles
    resolved_limit = min(500, max(1, limit if limit is not None else default_limit))

    user = await get_user(user_id) if user_id != "-1" else None
    registered_user_id = user.user_id if user is not None and user.is_registered() else None

    now = now_local()
    async with market_lock:
        async with get_session() as session:
            state = await ensure_market(session, now)
            if timeframe == "5m":
                raw_5m = await load_recent_candles(session, resolved_limit)
                candles: list[TradeCandleResponse] = []
                for candle in raw_5m:
                    minute = 8 * 60 + candle.slot * 5
                    hour, minute_of_hour = divmod(minute, 60)
                    dt = datetime.combine(candle.day, time(hour, minute_of_hour), tzinfo=TZ)
                    candles.append(
                        {
                            "time": int(dt.timestamp()),
                            "label": f"{candle.day:%m-%d} {hour:02d}:{minute_of_hour:02d}",
                            "day": candle.day.isoformat(),
                            "slot": candle.slot,
                            "open": candle.open,
                            "high": candle.high,
                            "low": candle.low,
                            "close": candle.close,
                            "volume": candle.volume or 0,
                        },
                    )
            else:
                raw_1d = await load_daily_candles(session, resolved_limit)
                candles = [
                    {
                        "time": int(datetime.combine(candle.day, time(8, 0), tzinfo=TZ).timestamp()),
                        "label": candle.day.isoformat(),
                        "day": candle.day.isoformat(),
                        "slot": None,
                        "open": candle.open,
                        "high": candle.high,
                        "low": candle.low,
                        "close": candle.close,
                        "volume": candle.volume,
                    }
                    for candle in raw_1d
                ]
            holding: Optional[Holding] = None
            if registered_user_id is not None:
                holding = await get_holding(session, registered_user_id, trading_day(now))
            # 会话退出后 ORM 实例会被分离、提交也会过期其属性，必须先在会话内把
            # MarketState / Holding 的字段取成纯值，否则会在会话外触发 DetachedInstanceError
            price = state.price
            market_day = state.day
            day_open = state.day_open or price
            prev_close = state.prev_close or price
            account = _build_account_info(user, holding, price) if user is not None and holding is not None else None
            await session.commit()

    change = round(price - prev_close, 6)
    change_pct = round(change / prev_close * 100, 4) if prev_close > 0 else 0.0
    gap_pct = round((day_open - prev_close) / prev_close * 100, 4) if prev_close > 0 else 0.0

    market_info: TradeMarketInfoResponse = {
        "symbol": "MOOK",
        "name": "Moonlark 证券交易所",
        "currency": "VimCoin",
        "trading": is_trading_time(now),
        "price": price,
        "day_open": day_open,
        "prev_close": prev_close,
        "change": change,
        "change_pct": change_pct,
        "gap_pct": gap_pct,
        "day": market_day.isoformat() if market_day is not None else None,
        "daily_limit": config.trade_daily_limit,
        "fee_rate": config.trade_fee_rate,
        "server_time": int(now.replace(tzinfo=TZ).timestamp()),
    }
    return {
        "timeframe": timeframe,
        "market": market_info,
        "candles": candles,
        "account": account,
    }


async def _execute_trade_order(
    side: Literal["buy", "sell"],
    user_id: str,
    raw_amount: str,
) -> TradeOrderResponse:
    amount = raw_amount.strip()
    if not amount:
        error_key = "error.invalid_buy_amount" if side == "buy" else "error.invalid_sell_amount"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=await lang.text(error_key, user_id),
        )
    user = await get_user(user_id, writable=True)
    if not user.is_registered():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="用户未注册")
    if await user.is_down():
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="当前处于倒地状态，暂时无法交易")
    async with market_lock:
        async with get_session() as session:
            now = now_local()
            state = await ensure_market(session, now)
            try:
                if side == "buy":
                    result = await execute_buy(session, state, user, amount, now)
                else:
                    result = await execute_sell(session, state, user, amount, now)
            except TradeError as error:
                await session.commit()
                detail = await lang.text(error.key, user_id, *error.format_args)
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail) from error
            await session.commit()
    message_key = "web.buy_success" if side == "buy" else "web.sell_success"
    message = await lang.text(
        message_key,
        user_id,
        shares=result.shares,
        price=f"{result.price:.2f}",
        amount=f"{result.amount:.2f}",
    )
    return {
        "success": True,
        "side": result.side,
        "shares": result.shares,
        "price": result.price,
        "gross": result.gross,
        "fee": result.fee,
        "amount": result.amount,
        "impact": result.impact,
        "new_price": result.new_price,
        "shares_after": result.shares_after,
        "frozen_after": result.frozen_after,
        "sellable_after": result.sellable_after,
        "average_cost_after": result.average_cost_after,
        "daily_bought": result.daily_bought,
        "daily_sold": result.daily_sold,
        "daily_limit": config.trade_daily_limit,
        "balance_after": result.balance_after,
        "capped_reason": result.capped_reason,
        "message": message,
    }


@app.post("/api/trade/buy")
async def post_trade_buy(data: TradeOrderRequest, user_id: str = get_user_id()) -> TradeOrderResponse:
    return await _execute_trade_order("buy", user_id, data.amount)


@app.post("/api/trade/sell")
async def post_trade_sell(data: TradeOrderRequest, user_id: str = get_user_id()) -> TradeOrderResponse:
    return await _execute_trade_order("sell", user_id, data.amount)
