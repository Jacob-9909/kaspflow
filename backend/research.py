"""불변 전략 버전과 단일 현금 잔고를 쓰는 일봉 검증."""
from __future__ import annotations

from datetime import date
from functools import cache
from hashlib import sha256
import json
import math
from typing import Annotated, Literal

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

import fundamental_history as fh
import indicators as ta
import strategies as st
import validation

router = APIRouter()
SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.strategy_version (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, name text NOT NULL,
    version integer NOT NULL, definition jsonb NOT NULL, created_at timestamptz DEFAULT now(),
    UNIQUE(name,version)
);
CREATE TABLE IF NOT EXISTS stock.research_run (
    id text PRIMARY KEY, strategy_id text NOT NULL, request jsonb NOT NULL,
    snapshot jsonb NOT NULL, result jsonb NOT NULL, created_at timestamptz DEFAULT now()
);
"""


def configure(db_getter):
    global _db
    _db = db_getter


def _ema(df, params):
    line = ta.ema(df.Close, params["n"])
    return (df.Close > line).astype(float), {"EMA": st._last(line)}


def _dual_mom(df, params):
    c = df.Close
    r63 = c / c.shift(params["fast"]) - 1
    r126 = c / c.shift(params["slow"]) - 1
    sma_long = ta.sma(c, params["trend"])
    sma_exit = ta.sma(c, params["exit_ma"])
    entry = (r63 > 0) & (r126 > 0) & (c > sma_long)
    exit_ = (c < sma_exit) | (r63 < -0.05)
    return st._hold(entry, exit_), {
        f"{params['fast']}일 수익률": st._last(r63),
        f"{params['slow']}일 수익률": st._last(r126),
        f"SMA{params['trend']}": st._last(sma_long),
        f"SMA{params['exit_ma']}": st._last(sma_exit),
    }


def _trend_pullback(df, params):
    c = df.Close
    sma_fast = ta.sma(c, params["fast"])
    sma_slow = ta.sma(c, params["slow"])
    rsi = ta.rsi(c, params["rsi_n"])
    entry = (c > sma_slow) & (sma_fast > sma_slow) & (rsi < params["buy"])
    exit_ = (rsi > params["sell"]) | (c < sma_fast)
    return st._hold(entry, exit_), {
        f"SMA{params['fast']}": st._last(sma_fast),
        f"SMA{params['slow']}": st._last(sma_slow),
        f"RSI{params['rsi_n']}": st._last(rsi),
    }


def _donchian_trend(df, params):
    c = df.Close
    sma_long = ta.sma(c, params["trend"])
    hi = df.High.rolling(params["entry"], min_periods=params["entry"]).max().shift(1)
    lo = df.Low.rolling(params["exit"], min_periods=params["exit"]).min().shift(1)
    entry = (c > sma_long) & (c > hi)
    exit_ = c < lo
    return st._hold(entry, exit_), {
        f"SMA{params['trend']}": st._last(sma_long),
        f"{params['entry']}일 최고가": st._last(hi),
        f"{params['exit']}일 최저가": st._last(lo),
    }


# 검토·테스트한 함수만 이 목록에 추가한다. 코드 변경 시 기존 키를 두고 새 버전을 등록한다.
PYTHON = (
    st.Strategy("ema_v1", "EMA 추세 · Python v1", "trend", "Python", "종가가 EMA 위면 보유",
                ({"n": 20},), _ema),
    st.Strategy("dual_mom_v1", "듀얼 모멘텀 · 추세 필터", "trend", "Python",
                "63일·126일 수익률 양수 및 200일선 위에서 진입, 100일선 이탈 또는 63일 -5% 미만 시 청산",
                ({"fast": 63, "slow": 126, "trend": 200, "exit_ma": 100},), _dual_mom),
    st.Strategy("trend_pullback_v1", "상승추세 눌림목 스윙", "reversion", "Python",
                "정배열(50>200) 및 200일선 위에서 RSI(14)<40 진입, RSI>70 또는 50일선 이탈 시 청산",
                ({"fast": 50, "slow": 200, "rsi_n": 14, "buy": 40, "sell": 70},), _trend_pullback),
    st.Strategy("donchian_trend_v1", "장기 추세 터틀 돌파", "trend", "Python",
                "200일선 위에서 20일 신고가 돌파 진입, 10일 신저가 이탈 시 청산",
                ({"trend": 200, "entry": 20, "exit": 10},), _donchian_trend),
)
REGISTERED = {s.key: s for s in (*st.STRATEGIES, *PYTHON)}


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)


Indicator = Literal["close", "sma", "ema", "rsi", "volume", "volume_sma", "high", "low",
                    "rev_growth_yoy", "eps_growth_yoy", "net_margin", "net_income"]


class Condition(Input):
    left: Indicator
    period: int = Field(default=20, ge=1, le=500)
    op: Literal[">", "<", ">=", "<=", "cross_up", "cross_down"]
    right: Indicator | Literal["value"]
    value: float = Field(ge=-1e12, le=1e12)

    @model_validator(mode="after")
    def check_period(self):
        if self.right not in ("value", "close", "volume", *fh.FIELDS) and not (self.value.is_integer() and 1 <= self.value <= 500):
            raise ValueError("지표 기간은 1~500 사이의 정수입니다.")
        return self


class Group(Input):
    join: Literal["and", "or"] = "and"
    rules: list[Condition] = Field(default_factory=list, max_length=8)


class Definition(Input):
    name: str = Field(min_length=1, max_length=50, pattern=r"^[^\x00-\x1f]+$")
    base: str | None = None
    variant: int = Field(default=0, ge=0)
    entry: Group = Field(default_factory=Group)
    exit: Group = Field(default_factory=Group)
    confirm: int = Field(default=1, ge=1, le=10)

    @model_validator(mode="after")
    def check_rules(self):
        if self.base is None:
            if not self.entry.rules or not self.exit.rules or self.variant:
                raise ValueError("직접 작성할 때는 진입과 청산 조건이 모두 필요합니다.")
        else:
            base = REGISTERED.get(self.base)
            if not base or self.variant >= len(base.grid):
                raise ValueError("등록되지 않은 전략 또는 설정입니다.")
            if base.kind == "breakout" and (self.entry.rules or self.exit.rules or self.confirm != 1):
                raise ValueError("장중 돌파에는 종가 조건을 추가할 수 없습니다.")
        return self


def _item(key, definition):
    base = REGISTERED.get(definition.base)
    return dict(id=key, label=definition.name, kind=base.kind if base else "position",
                rule=base.rule if base else "직접 작성한 진입·청산 조건", definition=definition.model_dump(),
                grid=base.grid if base else [])


BUILTINS = [_item(s.key, Definition(name=s.label, base=s.key)) for s in REGISTERED.values()]


def catalog(db):
    with db.pool.connection() as c:
        rows = c.execute("SELECT id,version,definition FROM stock.strategy_version ORDER BY id DESC").fetchall()
    return BUILTINS + [dict(_item(f"user-{key}", Definition(**value)), label=f"{value['name']} v{version}")
                       for key, version, value in rows]


def verified(db):
    with db.pool.connection() as c:
        return {row[0] for row in c.execute("SELECT DISTINCT strategy_id FROM stock.research_run")}


@router.get("/strategies")
def list_strategies():
    return catalog(_db())


@router.post("/strategies")
def publish(body: Definition):
    with _db().pool.connection() as c, c.transaction():
        c.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (body.name,))
        key, version = c.execute("""
            INSERT INTO stock.strategy_version(name,version,definition)
            SELECT %s,COALESCE(MAX(version),0)+1,%s FROM stock.strategy_version WHERE name=%s
            RETURNING id,version""", (body.name, Jsonb(body.model_dump()), body.name)).fetchone()
    return dict(_item(f"user-{key}", body), label=f"{body.name} v{version}")


def _get(items, key):
    for item in items:
        if item["id"] == key:
            return item
    raise HTTPException(404, "등록된 전략 버전을 찾지 못했습니다.")


def _fields(item):
    return {rule[side] for group in ("entry", "exit") for rule in item["definition"][group]["rules"]
            for side in ("left", "right") if rule[side] in fh.FIELDS}


def _enrich(db, symbol, df, *items):
    fields = set().union(*(_fields(item) for item in items if item))
    return fh.attach(db, symbol, df) if fields and symbol else df


def _indicator(df, name, n):
    if name in fh.FIELDS:
        return pd.to_numeric(df[name], errors="coerce") if name in df else pd.Series(np.nan, index=df.index)
    if name == "value":
        return pd.Series(n, index=df.index)
    if name == "close":
        return df.Close
    if name == "volume":
        return df.Volume
    n = int(n)
    if name == "volume_sma":
        return ta.sma(df.Volume, n)
    if name == "high":
        return df.High.rolling(n).max().shift()
    if name == "low":
        return df.Low.rolling(n).min().shift()
    return {"sma": ta.sma, "ema": ta.ema, "rsi": ta.rsi}[name](df.Close, n)


def _group(df, group, evidence, title):
    results = []
    for i, rule in enumerate(group.rules, 1):
        a = _indicator(df, rule.left, rule.period)
        b = _indicator(df, rule.right, rule.value)
        if rule.op == "cross_up":
            ok = (a > b) & (a.shift() <= b.shift())
        elif rule.op == "cross_down":
            ok = (a < b) & (a.shift() >= b.shift())
        else:
            ok = {">": a.gt, "<": a.lt, ">=": a.ge, "<=": a.le}[rule.op](b)
        results.append(ok)
        evidence[f"{title} {i} · {rule.op}"] = (a, b, ok)
    table = pd.concat(results, axis=1)
    return table.all(axis=1) if group.join == "and" else table.any(axis=1)


def _calculate(item, df):
    d = Definition(**item["definition"])
    base = REGISTERED.get(d.base)
    evidence = {}
    known = pd.Series(True, index=df.index)
    if base:
        target = base.fn(df, base.grid[d.variant])[0]
        if base.kind == "breakout":
            return target, evidence
        if not target.index.equals(df.index) or not target.isin([0, 1]).all():
            raise ValueError("Python 전략이 올바른 보유 상태를 반환하지 않았습니다.")
        if not (d.entry.rules or d.exit.rules or d.confirm > 1):
            return target, evidence
        entry, exit_ = target.eq(1), target.eq(0)
    else:
        entry, exit_ = pd.Series(True, index=df.index), pd.Series(False, index=df.index)
    if d.entry.rules:
        entry &= _group(df, d.entry, evidence, "진입")
    if d.exit.rules:
        exit_ |= _group(df, d.exit, evidence, "청산")
    # 재무 정보가 하나라도 누락되면 진입·청산을 모두 보류한다.
    for group in (d.entry, d.exit):
        for rule in group.rules:
            for side, n in ((rule.left, rule.period), (rule.right, rule.value)):
                if side in fh.FIELDS:
                    available = _indicator(df, side, n).notna()
                    known &= available
                    if rule.op.startswith("cross_"):
                        known &= available.shift(fill_value=False)
    entry &= known
    exit_ &= known
    if d.confirm > 1:
        # 교차 이벤트도 한 번 발생하면 재진입 신호가 나오기 전까지 목표 상태를 유지한다.
        target = st._hold(entry, exit_)
        exit_ = (target.eq(0) & known).rolling(d.confirm).sum().eq(d.confirm)
        entry = target.eq(1) & known
    return st._hold(entry, exit_).where(known), evidence


def signal(db, strategy_id: str, df, symbol=None):
    item = _get(catalog(db), strategy_id)
    if item["kind"] != "position":
        raise HTTPException(422, "장중 돌파 전략은 종가 모의매매를 지원하지 않습니다.")
    return _calculate(item, _enrich(db, symbol, df, item))[0]


def evaluate(db, df, symbol=None, *, with_missing=False):
    active, missing = [], []
    if not df.empty:
        items = [item for item in catalog(db) if item["kind"] == "position"]
        df = _enrich(db, symbol, df, *items)
        for item in items:
            target = _calculate(item, df)[0].iloc[-1]
            if pd.isna(target):
                missing.append(item["label"])
            elif target == 1:
                active.append(item["label"])
    return (active, missing) if with_missing else active


Symbol = Annotated[str, StringConstraints(pattern=r"^[A-Z][A-Z0-9.-]{0,11}$")]


class Request(Input):
    strategy_id: str = Field(min_length=1, max_length=80)
    compare_id: str | None = Field(default=None, max_length=80)
    symbols: list[Symbol] = Field(min_length=1, max_length=20)
    start: date | None = None
    end: date | None = None
    capital: float = Field(default=10000, ge=1, le=1e10)
    fee: float = Field(default=5, ge=0, le=500)
    slip: float = Field(default=5, ge=0, le=500)
    cap: float = Field(default=100, gt=0, le=100)
    stop_loss: float | None = Field(default=None, gt=0, lt=100)
    take_profit: float | None = Field(default=None, gt=0, le=1000)
    trailing_stop: float | None = Field(default=None, gt=0, lt=100)

    @model_validator(mode="after")
    def check_range(self):
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("중복 종목을 제거해 주세요.")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("종료일은 시작일보다 늦어야 합니다.")
        return self


def _prepare(item, frame, days):
    target, evidence = _calculate(item, frame)
    breakout = item["kind"] == "breakout"
    if breakout:
        trigger = frame.High.ge(target)
        trigger.iloc[-1] = False
    else:
        trigger = target.shift(fill_value=0)
    d = item["definition"]
    base = REGISTERED.get(d["base"])

    @cache
    def reason(day):
        i = frame.index.get_loc(day) - 1
        if i < 0:
            return ""
        prior = frame.iloc[i]
        parts = [f"{frame.index[i]:%Y-%m-%d} 종가 {prior.Close:.2f}"]
        if breakout:
            parts.append(f"돌파선 {target.loc[day]:.2f}")
        elif base:
            levels = base.fn(frame.iloc[:i+1], base.grid[d["variant"]])[1]
            parts.extend(f"{key} {value:.2f}" for key, value in levels.items() if value is not None)
        if _fields(item) and "fundamental_filed" in frame and pd.notna(prior.fundamental_filed):
            parts.append(f"SEC 공시 {prior.fundamental_filed} ({prior.fundamental_start}~{prior.fundamental_end})")
        for key, (a, b, ok) in evidence.items():
            if pd.notna(a.iloc[i]) and pd.notna(b.iloc[i]):
                parts.append(f"{key} ({a.iloc[i]:.2f}, {b.iloc[i]:.2f}) {'충족' if ok.iloc[i] else '미충족'}")
        return " · ".join(parts)

    return trigger.loc[days].tolist(), target.loc[days].tolist(), reason


def portfolio(req, frames, days, item, plan, long_share=0., label=None):
    """입력 순서가 우선순위. 종목 한도는 최초 원금 기준이며 잔고를 공유한다."""
    buy = (1 + req.slip/10000) * (1 + req.fee/10000)
    sell = (1 - req.slip/10000) * (1 - req.fee/10000)
    cash = req.capital
    positions, trades, skips, curve, exposure = {}, [], [], [], []
    turnover = costs = 0.
    bars = {s: frames[s].loc[days, ["Open", "High", "Low", "Close"]].to_numpy(float).tolist() for s in req.symbols}
    breakout = item["kind"] == "breakout"
    allocation = req.capital * req.cap / 100
    # 장기분은 첫 시가에 균등 배분하고 만기까지 평가만 한다.
    long_budget = min(allocation, req.capital / len(req.symbols)) * long_share
    reserved = 0.
    stop_loss = getattr(req, "stop_loss", None)
    take_profit = getattr(req, "take_profit", None)
    trailing_stop = getattr(req, "trailing_stop", None)
    for i, day in enumerate(days):
        stamp = str(day.date())
        exited_today = set()
        for (s, long), trade in list(positions.items()):
            queued_exit = trade.get("queued_exit")
            if long or (not queued_exit and not breakout and (pd.isna(plan[s][0][i]) or plan[s][0][i] == 1)):
                continue
            px = bars[s][i][0]
            qty = trade["qty"]
            cash += qty * px * sell
            turnover += qty * px
            costs += qty * px * (1 - sell)
            why_out = queued_exit or ("돌파 다음 날 시가" if breakout else plan[s][2](day))
            trade.update(exit=i, price_out=px, net_out=px * sell, open=False,
                         high=max(trade["high"], px), low=min(trade["low"], px),
                         why_out=why_out)
            del positions[s, long]
            if not long:
                exited_today.add(s)

        for long, budget in ((True, long_budget), (False, allocation - long_budget)):
            if (long and i) or (not long and long_share == 1) or not budget:
                continue
            for s in req.symbols:
                if (s, long) in positions or (not long and (s in exited_today or plan[s][0][i] != 1)):
                    continue
                op, high, low, close = bars[s][i]
                intraday = breakout and not long
                px = max(op, plan[s][1][i]) if intraday else op
                available = cash if long else max(0., cash - reserved)
                qty = math.floor(min(available, budget) / (px * buy))
                if qty < 1:
                    if long or intraday or i == 0 or plan[s][0][i-1] != 1:
                        skips.append(dict(symbol=s, date=stamp, reason="배분 한도 부족" if budget < px*buy else "현금 부족"))
                    continue
                cash -= qty * px * buy
                costs += qty * px * (buy - 1)
                turnover += qty * px
                trade = dict(symbol=s, long=long, entry=i, qty=qty, price_in=px, net_in=px*buy,
                             why_in="첫 시가 매수" if long else plan[s][2](day),
                             open=True, high=px, low=px, why_out="마지막 종가 평가")
                positions[s, long] = trade
                trades.append(trade)

            if long:
                reserved = max(0., cash - req.capital * (1 - long_share))
        value = 0.
        for (s, long), t in positions.items():
            _, high, low, close = bars[s][i]
            # 돌파 당일 저가는 진입 전일 수 있으므로 진입가와 종가만 하한 후보로 쓴다.
            if breakout and not long and i == t["entry"]:
                low = min(close, t["price_in"])
            t.update(high=max(high, t["high"]), low=min(low, t["low"]), exit=i, net_out=close, price_out=close)
            if not long and not breakout:
                if stop_loss is not None and close <= t["price_in"] * (1 - stop_loss / 100):
                    t["queued_exit"] = f"손절 기준 이탈 (-{stop_loss:g}%)"
                elif take_profit is not None and close >= t["price_in"] * (1 + take_profit / 100):
                    t["queued_exit"] = f"목표 수익 도달 (+{take_profit:g}%)"
                elif trailing_stop is not None and close <= t["high"] * (1 - trailing_stop / 100):
                    t["queued_exit"] = f"트레일링 스톱 이탈 (-{trailing_stop:g}%)"
            value += t["qty"] * close
        curve.append(cash + value)
        exposure.append(value / curve[-1])
    for t in trades:
        t.pop("queued_exit", None)
        t.update(days=t["exit"] - t["entry"] + int(t["open"]), profit=t["qty"] * (t["net_out"] - t["net_in"]),
                 ret=t["net_out"] / t["net_in"] - 1)
    equity = np.r_[req.capital, curve]
    folds = validation._folds(len(days))
    start = folds[0][1] if folds else None
    cagr = (curve[-1] / req.capital) ** (252 / max(len(days), 1)) - 1 if curve[-1] > 0 else -1.0
    daily_rets = np.diff(equity) / equity[:-1]
    sd = float(np.std(daily_rets, ddof=1)) if len(daily_rets) >= 20 else 0.0
    sharpe = float(np.mean(daily_rets) / sd * math.sqrt(252)) if sd > 0 else 0.0
    closed = [t for t in trades if not t["open"]]
    wins = [t["profit"] for t in closed if t["profit"] > 0]
    losses = [t["profit"] for t in closed if t["profit"] <= 0]
    win_rate = len(wins) / len(closed) if closed else None
    profit_factor = (min(sum(wins) / -sum(losses), 99.0) if losses else (99.0 if wins else None)) if closed else None
    return dict(label=label or item["label"], cash=cash, invested=value, curve=curve, trades=trades, skips=skips,
                profit=curve[-1]-req.capital, ret=curve[-1]/req.capital-1, cagr=float(cagr),
                sharpe=round(sharpe, 3), closed_trades=len(closed),
                win_rate=None if win_rate is None else round(float(win_rate), 4),
                profit_factor=None if profit_factor is None else round(float(profit_factor), 3),
                costs=costs,
                drawdown=float((equity/np.maximum.accumulate(equity)-1).min()), exposure=float(np.mean(exposure)),
                turnover=turnover/req.capital, oos=curve[-1]/equity[start]-1 if start else None,
                oos_start=str(days[start].date()) if start else None)


def compare(req, frames, item, other=None):
    data = {}
    for s in req.symbols:
        df = frames[s]
        if req.end:
            df = df.loc[:str(req.end)]
        if df.empty or not df.index.is_monotonic_increasing or not df.index.is_unique:
            raise HTTPException(422, f"{s} 일봉이 부족하거나 날짜가 잘못됐습니다.")
        values = df[["Open", "High", "Low", "Close", "Volume"]].to_numpy(float)
        if not np.isfinite(values).all() or (values[:, :4] <= 0).any() or (values[:, 4] < 0).any():
            raise HTTPException(422, f"{s} 일봉의 가격이나 거래량이 잘못됐습니다.")
        data[s] = df
    start = max(df.index[0] for df in data.values())
    if req.start:
        start = max(start, pd.Timestamp(req.start))
    days = next(iter(data.values())).loc[start:].index
    if len(days) < 2 or any(not df.loc[start:].index.equals(days) for df in data.values()):
        raise HTTPException(422, "같은 기간의 일봉이 부족하거나 누락됐습니다. 종목과 기간을 확인해 주세요.")
    plan = {s: _prepare(item, data[s], days) for s in req.symbols}
    rows = [portfolio(req, data, days, item, plan), portfolio(req, data, days, item, {}, 1., "단순 보유"),
            portfolio(req, data, days, item, plan, .5, "장기 50% 병행")]
    plans = [(item, plan)]
    if other:
        second = {s: _prepare(other, data[s], days) for s in req.symbols}
        rows.append(portfolio(req, data, days, other, second))
        plans.append((other, second))
    fundamentals = {}
    if any(_fields(strategy) for strategy, _ in plans):
        for s, df in data.items():
            fundamentals[s] = dict(fh.snapshot(df.loc[days]), missing={
                strategy["id"]: int(pd.isna(steps[s][1]).sum())
                for strategy, steps in plans if _fields(strategy)
            })
    return dict(request=req.model_dump(mode="json"), days=days.strftime("%Y-%m-%d").tolist(), rows=rows,
                strategy=item, comparison=other, fundamentals=fundamentals,
                bars={s: df.loc[days, ["Open", "High", "Low", "Close", "Volume"]].values.tolist()
                      for s, df in data.items()})


@router.post("/backtests")
def backtest(body: Request):
    import scanner

    db = _db()
    items = catalog(db)
    item = _get(items, body.strategy_id)
    other = _get(items, body.compare_id) if body.compare_id else None
    frames = {}
    for s in body.symbols:
        try:
            df = scanner.history(db, s)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, f"{s}의 일봉을 불러오지 못했습니다.") from exc
        if df.empty:
            raise HTTPException(422, f"{s}의 일봉이 없습니다. 종목 기호를 확인해 주세요.")
        frames[s] = _enrich(db, s, df.loc[:str(body.end)] if body.end else df, item, other)
    snapshot = {s: [df.index.strftime("%Y-%m-%d").tolist(), df[["Open", "High", "Low", "Close", "Volume"]].values.tolist()]
                for s, df in frames.items()}
    uses_fundamentals = _fields(item) or (other and _fields(other))
    if uses_fundamentals:
        snapshot = {s: dict(bars=snapshot[s], fundamentals=fh.snapshot(df)) for s, df in frames.items()}
    request = body.model_dump(mode="json")
    key = sha256(json.dumps([4 if uses_fundamentals else 3, request, item, other, snapshot], sort_keys=True).encode()).hexdigest()
    with db.pool.connection() as c:
        old = c.execute("SELECT result FROM stock.research_run WHERE id=%s", (key,)).fetchone()
    if old:
        return old[0]
    result = dict(compare(body, frames, item, other), id=key)
    # 단일 종목의 기본형만 기존 변형 선택 검정과 나란히 본다. 비용과 잔고 모델이 달라 별도로 표시한다.
    base = item["definition"]["base"]
    if len(frames) == 1 and base in st.BY_KEY and validation._folds(len(result["days"])):
        sample = next(iter(frames.values())).loc[result["days"][0]:]
        report = validation.validate_all(sample, np.zeros(len(sample)), fee_bps=body.fee + body.slip)
        row = next(r for r in report["strategies"] if r["key"] == base)
        result["validation"] = dict(label=row["label"], dsr=row["dsr"], p=row["perm_p"],
                                    ret=row["wf"]["metrics"]["total_return"], folds=len(row["wf"]["folds"]))
    with db.pool.connection() as c:
        c.execute("""INSERT INTO stock.research_run(id,strategy_id,request,snapshot,result)
                     VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                  (key, body.strategy_id, Jsonb(request), Jsonb(snapshot), Jsonb(result)))
    return result


@router.get("/backtests")
def recent():
    with _db().pool.connection() as c:
        rows = c.execute("""SELECT id,created_at,request,result->'rows'->0->>'label'
                            FROM stock.research_run ORDER BY created_at DESC LIMIT 30""").fetchall()
    return [dict(id=key, date=stamp, request=req, label=label) for key, stamp, req, label in rows]


@router.get("/backtests/{key}")
def read_run(key: str):
    with _db().pool.connection() as c:
        row = c.execute("SELECT result FROM stock.research_run WHERE id=%s", (key,)).fetchone()
    if not row:
        raise HTTPException(404, "검증 기록이 없습니다.")
    return row[0]


class DiscoverRequest(Input):
    symbols: list[Symbol] = Field(min_length=1, max_length=20)
    start: date | None = None
    end: date | None = None
    capital: float = Field(default=10000, ge=1, le=1e10)
    fee: float = Field(default=5, ge=0, le=500)
    slip: float = Field(default=5, ge=0, le=500)
    cap: float = Field(default=100, gt=0, le=100)
    stop_loss: float | None = Field(default=None, gt=0, lt=100)
    take_profit: float | None = Field(default=None, gt=0, le=1000)
    trailing_stop: float | None = Field(default=None, gt=0, lt=100)
    include_user: bool = True

    @model_validator(mode="after")
    def check_range(self):
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("중복 종목을 제거해 주세요.")
        if self.start and self.end and self.start >= self.end:
            raise ValueError("종료일은 시작일보다 늦어야 합니다.")
        return self


def _summary_row(item, row, bh, missing_days=0):
    oos_excess = (row["oos"] - bh["oos"]) if (row["oos"] is not None and bh["oos"] is not None) else None
    return dict(
        strategy_id=item["id"] if item else "buy_hold",
        label=row["label"],
        rule=item["rule"] if item else "첫 시가 균등 배분 후 만기 보유",
        ret=float(row["ret"]),
        cagr=float(row["cagr"]),
        excess_ret=float(row["ret"] - bh["ret"]),
        sharpe=float(row["sharpe"]),
        drawdown=float(row["drawdown"]),
        oos=None if row["oos"] is None else float(row["oos"]),
        oos_excess=None if oos_excess is None else float(oos_excess),
        oos_start=row["oos_start"],
        trades=len(row["trades"]),
        closed_trades=int(row["closed_trades"]),
        win_rate=row["win_rate"],
        profit_factor=row["profit_factor"],
        costs=float(row["costs"]),
        exposure=float(row["exposure"]),
        turnover=float(row["turnover"]),
        profit=float(row["profit"]),
        missing_days=int(missing_days),
    )


def discover_strategies(items, frames, body: DiscoverRequest):
    data = {}
    for s in body.symbols:
        df = frames[s]
        if body.end:
            df = df.loc[:str(body.end)]
        if df.empty or not df.index.is_monotonic_increasing or not df.index.is_unique:
            raise HTTPException(422, f"{s} 일봉이 부족하거나 날짜가 잘못됐습니다.")
        values = df[["Open", "High", "Low", "Close", "Volume"]].to_numpy(float)
        if not np.isfinite(values).all() or (values[:, :4] <= 0).any() or (values[:, 4] < 0).any():
            raise HTTPException(422, f"{s} 일봉의 가격이나 거래량이 잘못됐습니다.")
        data[s] = df
    start = max(df.index[0] for df in data.values())
    if body.start:
        start = max(start, pd.Timestamp(body.start))
    days = next(iter(data.values())).loc[start:].index
    if len(days) < 2 or any(not df.loc[start:].index.equals(days) for df in data.values()):
        raise HTTPException(422, "같은 기간의 일봉이 부족하거나 누락됐습니다. 종목과 기간을 확인해 주세요.")

    candidates = [it for it in items if it["kind"] == "position" and (body.include_user or not it["id"].startswith("user-"))]
    if not candidates:
        raise HTTPException(422, "비교할 일봉 전략이 없습니다.")
    bh_row = portfolio(body, data, days, candidates[0], {}, 1., "단순 보유")
    ranked = []
    for item in candidates:
        plan = {s: _prepare(item, data[s], days) for s in body.symbols}
        missing_days = sum(int(pd.isna(plan[s][1]).sum()) for s in body.symbols) if _fields(item) else 0
        row = portfolio(body, data, days, item, plan)
        ranked.append(_summary_row(item, row, bh_row, missing_days=missing_days))
    ranked.sort(key=lambda r: (r["oos"] is not None, r["oos"] if r["oos"] is not None else r["ret"], r["sharpe"]), reverse=True)
    return dict(
        request=body.model_dump(mode="json"),
        start=str(days[0].date()),
        end=str(days[-1].date()),
        trading_days=len(days),
        benchmark=_summary_row(None, bh_row, bh_row),
        strategies=ranked,
    )


@router.post("/discover")
def discover(body: DiscoverRequest):
    import scanner

    db = _db()
    items = [it for it in catalog(db) if it["kind"] == "position" and (body.include_user or not it["id"].startswith("user-"))]
    if not items:
        raise HTTPException(422, "비교할 일봉 전략이 없습니다.")
    frames = {}
    for s in body.symbols:
        try:
            df = scanner.history(db, s)
        except (ValueError, OSError) as exc:
            raise HTTPException(422, f"{s}의 일봉을 불러오지 못했습니다.") from exc
        if df.empty:
            raise HTTPException(422, f"{s}의 일봉이 없습니다. 종목 기호를 확인해 주세요.")
        frames[s] = _enrich(db, s, df.loc[:str(body.end)] if body.end else df, *items)
    return discover_strategies(items, frames, body)
