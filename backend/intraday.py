"""저장된 정규장 5분봉 커버리지와 당일 청산 전략 검증."""
from datetime import date, timedelta
import math
from typing import Literal

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, model_validator

import indicators as ta
import scanner as s

router = APIRouter()
SCHEMA = ""  # 분봉 저장소와 수집 상태는 scanner.SCHEMA가 생성한다.


def configure(db_getter):
    global _db
    _db = db_getter


def now_utc():
    return pd.Timestamp.now(tz="UTC")


def check_range(start, end, now):
    if not s.CALENDAR.first_session.date() <= start <= end <= now.tz_convert(s.NY).date():
        raise HTTPException(422, "미국 거래소 달력 범위 안에서 오늘까지의 기간을 선택해 주세요.")


def expected_bars(day):
    return pd.date_range(s.CALENDAR.session_open(day) + s.STEP,
                         s.CALENDAR.session_close(day), freq=s.STEP)


def read(db, symbol, start, end, now):
    check_range(start, end, now)
    first = pd.Timestamp(start, tz=s.NY)
    through = pd.Timestamp(end + timedelta(days=1), tz=s.NY)
    with db.pool.connection() as c:
        rows = c.execute("SELECT at,open,high,low,close,volume FROM stock.desk_bar "
                         "WHERE symbol=%s AND at>=%s AND at<%s ORDER BY at",
                         (symbol, first.to_pydatetime(), through.to_pydatetime())).fetchall()
    frame = pd.DataFrame(rows, columns=["at", *s.OHLCV]).set_index("at").astype(float)
    return s.clean_minutes(frame, now)


def coverage(frame, start, end, now):
    check_range(start, end, now)
    sessions = []
    for day in s.CALENDAR.sessions_in_range(start, end):
        expected = expected_bars(day)
        count = len(frame.index.intersection(expected))
        if now < expected[-1]:
            status = "진행 중" if now >= expected[0] - s.STEP else "개장 전"
        else:
            status = "완전" if count == len(expected) else "결측" if count else "자료 없음"
        sessions.append(dict(date=str(day.date()), expected=len(expected), available=count, status=status))
    return dict(start=str(start), end=str(end), sessions=sessions,
                expected=sum(r["expected"] for r in sessions),
                available=sum(r["available"] for r in sessions),
                complete=sum(r["status"] == "완전" for r in sessions))


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    start: date
    end: date
    mode: Literal["price", "sma", "rsi"] = "sma"
    entry: float | None = Field(default=None, gt=0)
    stop: float | None = Field(default=None, gt=0)
    target: float | None = Field(default=None, gt=0)
    period: int = Field(default=14, ge=2, le=75)
    rsi_buy: float = Field(default=30, ge=0, le=100)
    rsi_sell: float = Field(default=70, ge=0, le=100)
    capital: float = Field(default=10000, ge=1, le=1e10)
    fee: float = Field(default=5, ge=0, le=500)
    slip: float = Field(default=5, ge=0, le=500)

    @model_validator(mode="after")
    def check(self):
        if self.mode == "price" and (self.entry is None
                or self.stop is not None and self.stop >= self.entry
                or self.target is not None and self.target <= self.entry):
            raise ValueError("손절가 < 진입가 < 목표가 순서로 입력해 주세요.")
        if self.rsi_buy >= self.rsi_sell:
            raise ValueError("RSI 매수 기준은 매도 기준보다 작아야 합니다.")
        return self


def signals(req, close):
    if req.mode == "price":
        entry = (close.shift() < req.entry) & (close >= req.entry)
        exit_ = pd.Series(False, index=close.index)
        if req.stop is not None:
            exit_ |= close <= req.stop
        if req.target is not None:
            exit_ |= close >= req.target
    elif req.mode == "sma":
        avg = ta.sma(close, req.period)
        entry = (close.shift() <= avg.shift()) & (close > avg)
        exit_ = close <= avg
    else:
        rsi = ta.rsi(close, req.period)
        entry, exit_ = rsi <= req.rsi_buy, rsi >= req.rsi_sell
    return entry.shift(fill_value=False), exit_.shift(fill_value=False)


def seconds(stamp):
    return int(stamp.timestamp())


def simulate(req, frame, now):
    data = coverage(frame, req.start, req.end, now)
    trades = []
    cash = req.capital
    buy = (1 + req.slip / 10000) * (1 + req.fee / 10000)
    sell = (1 - req.slip / 10000) * (1 - req.fee / 10000)
    equity = [cash]
    for session in data["sessions"]:
        if session["status"] != "완전":
            continue
        day = frame.loc[expected_bars(session["date"])]
        entry, exit_ = signals(req, day.Close)
        trade = None
        for i, (stamp, op, _, _, close, _) in enumerate(day.itertuples(name=None)):
            last = i == len(day) - 1
            open_time = seconds(stamp - s.STEP)
            if trade is not None and (exit_.iat[i] or last):
                at_open = bool(exit_.iat[i])
                px = op if at_open else close
                qty = trade["qty"]
                net = qty * px * sell
                gross = qty * (px - trade["price_in"])
                profit = net - trade["spent"]
                cash += net
                trades.append(dict(trade, exit=seconds(stamp), exit_time=open_time if at_open else seconds(stamp),
                                   price_out=px, profit=profit, cost=gross-profit,
                                   ret=profit/trade["spent"], reason="청산 조건" if at_open else "정규장 종료"))
                trade = None
            elif trade is None and entry.iat[i]:
                # 신호는 직전 확정 봉, 체결은 현재 봉 시가. 정규장 마지막 봉에서는 신규 진입을 보류한다.
                if not last and (qty := math.floor(cash / (op * buy))) > 0:
                    spent = qty * op * buy
                    cash -= spent
                    trade = dict(date=session["date"], entry=seconds(stamp), entry_time=open_time,
                                 price_in=op, qty=qty, spent=spent)
            equity.append(cash + (trade["qty"] * close if trade else 0))
    values = np.array(equity)
    return dict(coverage=data, trades=trades, capital=req.capital, cash=cash,
                profit=cash-req.capital if data["complete"] else None,
                ret=cash/req.capital-1 if data["complete"] else None,
                costs=sum(t["cost"] for t in trades),
                drawdown=float((values / np.maximum.accumulate(values)-1).min()) if data["complete"] else None)


@router.get("/intraday/coverage/{symbol}")
def get_coverage(symbol: str, start: date, end: date):
    symbol = s._symbol(symbol)
    db, now = _db(), now_utc()
    data = coverage(read(db, symbol, start, end, now), start, end, now)
    with db.pool.connection() as c, c.cursor(row_factory=dict_row) as cur:
        plan = cur.execute("SELECT price,stop,target,version,updated_at FROM stock.desk_plan "
                           "WHERE symbol=%s", (symbol,)).fetchone()
        sync = cur.execute("SELECT attempted_at,succeeded_at,error FROM stock.desk_bar_sync "
                           "WHERE symbol=%s", (symbol,)).fetchone()
        bounds = cur.execute("SELECT min(at) AS first,max(at) AS last FROM stock.desk_bar WHERE symbol=%s",
                             (symbol,)).fetchone()
    return dict(data, plan=plan, sync=sync, bounds=bounds, source=s.SOURCE)


@router.post("/intraday/backfill/{symbol}")
def backfill(symbol: str):
    symbol = s._symbol(symbol)
    if error := s.backfill(_db(), symbol, force=True):
        raise HTTPException(503, error)
    return {"ok": True}


@router.post("/intraday/backtest/{symbol}")
def backtest(symbol: str, body: Request):
    symbol, now = s._symbol(symbol), now_utc()
    return simulate(body, read(_db(), symbol, body.start, body.end, now), now)


@router.get("/intraday/session/{symbol}")
def session_chart(symbol: str, day: date):
    frame = read(_db(), s._symbol(symbol), day, day, now_utc())
    return [[seconds(stamp), *values] for stamp, *values in frame.itertuples(name=None)]
