"""저장된 워크포워드 구간을 재생하고 앞 구간에서 고른 가설을 뒤에서 비교한다."""
import asyncio
import json
import logging
from typing import Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

import backtest as bt
import market
import strategies

CAPITAL = 10_000
RULES = {
    "delay": "매수 조건이 이틀 연속 유지되면 다음 시가에 진입",
    "wait": "매도 조건이 이틀 연속 유지되면 다음 시가에 청산",
    "market": "전일 SPY 종가가 200일선 위일 때만 신규 진입",
    "higher": "돌파 기준가를 0.5% 높여 진입",
}


class Hypothesis(BaseModel):
    rule: Literal["delay", "wait", "market", "higher"]
    reason: str = Field(min_length=1, max_length=220)


def snapshot(prices, rf, spy):
    bars = {k: values[:len(rf)] for k, values in prices.items()}
    aligned = spy.reindex(pd.to_datetime(bars["t"]), method="ffill")
    return {"bars": bars, "rf": rf.tolist(), "spy": [None if pd.isna(x) else float(x) for x in aligned],
            "fee": bt.FEE_BPS / 10000}


def inputs(run, key):
    saved = run.get("replay")
    if not saved:
        raise LookupError("이 기록에는 복기용 일봉이 없습니다. 종목 분석을 다시 실행해 주세요.")
    row = next((s for s in run["validation"]["strategies"] if s["key"] == key), None)
    if not row or not row["wf"] or key not in strategies.BY_KEY:
        raise LookupError("이 전략은 검증 구간이 없습니다.")
    df = market.frame(saved["bars"])
    spy = pd.Series(saved["spy"], index=df.index, dtype=float)
    mean = spy.rolling(200).mean()
    regime = (spy > mean).astype("boolean").where(mean.notna())
    return df, np.array(saved["rf"]), regime, row["wf"]["folds"], saved["fee"]


def signals(df, strategy, folds):
    breakout = strategy.kind == "breakout"
    signal = pd.Series(np.nan if breakout else 0., index=df.index)
    variants = {}
    for fold in folds:
        # 저장 경로는 정수 기간도 실수로 직렬화한다. 원래 그리드의 타입을 복원한다.
        params = next((p for p in strategy.grid if p == fold["params"]), None)
        if params is None:
            raise LookupError("저장된 전략 설정을 재현할 수 없습니다. 새 분석을 실행해 주세요.")
        variant = tuple(sorted(params.items()))
        if variant not in variants:
            variants[variant] = strategy.fn(df, params)[0]
        start = df.index.searchsorted(fold["oos_start"]) - int(not breakout)
        end = df.index.searchsorted(fold["oos_end"], side="right") - int(not breakout)
        start = max(0, start)
        signal.iloc[start:end] = variants[variant].iloc[start:end]
    return signal


def replay(df, strategy, signal, rf, fee):
    if strategy.kind == "breakout":
        return bt.breakout_returns(df, signal, rf, fee)
    returns, held = bt.position_returns(df, signal, rf, fee)
    return returns, held, bt.extract_trades(df, held, fee)


def ledger(df, strategy, signal, rf, fee, regime, start):
    returns, held, trades = replay(df, strategy, signal, rf, fee)
    returns[:start] = 0
    equity = CAPITAL * np.cumprod(1 + returns)
    before = np.r_[CAPITAL, equity[:-1]]
    interest = float(np.sum(before[start:] * (1-held[start:]) * rf[start:]))
    breakout = strategy.kind == "breakout"
    opens = df.Open.to_numpy()
    closes = df.Close.to_numpy()
    highs = df.High.to_numpy()
    rows = []
    for t in trades:
        e, x = df.index.get_loc(t["entry"]), df.index.get_loc(t["exit"])
        entry, end = t["entry_px"], t["exit_px"]
        closed = not t["open"]
        # 연속 돌파는 전날 물량을 시가에 청산한 대금으로 당일 재진입한다.
        capital = before[e]
        if breakout and held[e-1]:
            capital *= opens[e] * (1-fee) / closes[e-1]
        if breakout:
            profit = capital * t["ret"]
        else:
            profit = equity[x] - capital - (before[x]*rf[x] if closed else 0)
        high = highs[e:x+int(not closed)].max()
        peak = max(high, end, entry) / entry - 1
        after = [float(closes[x+n]/end-1) if closed and x+n < len(df) else None for n in (5, 10, 20)]
        delay = None
        if not breakout and e+1 < x+int(not closed):
            # 동일한 청산일을 유지하고 진입만 하루 늦춘다. 대기일 이자는 매매손익에서 제외한다.
            delayed_cost = capital * (1 + rf[e])
            first_close = delayed_cost * (closes[e+1] / opens[e+1] - fee)
            proceeds = first_close * end / closes[e+1]
            if closed:
                proceeds -= first_close * closes[x-1] / closes[e+1] * fee
            delay = float(proceeds - delayed_cost - profit)
        state = regime.iloc[e-1]
        rows.append({"entry": str(t["entry"].date()), "exit": str(t["exit"].date()),
                     "entry_px": entry, "exit_px": end, "open": t["open"], "days": t["days"],
                     "profit": float(profit), "ret": float(profit/capital), "after": after,
                     "peak": float(peak), "giveback": float(peak - (end/entry-1)), "delay": delay,
                     "regime": "자료 부족" if pd.isna(state) else "200일선 위" if state else "200일선 이하"})
    return {"trades": rows, "interest": interest, "profit": float(equity[-1]-CAPITAL)}


def report(run, key):
    df, rf, regime, folds, fee = inputs(run, key)
    strategy = strategies.BY_KEY[key]
    start = df.index.get_loc(folds[0]["oos_start"])
    result = ledger(df, strategy, signals(df, strategy, folds), rf, fee, regime, start)
    expected = next(s["wf"]["metrics"]["total_return"] for s in run["validation"]["strategies"] if s["key"] == key)
    if expected is None or abs(result["profit"]/CAPITAL - expected) > .000051:
        raise LookupError("저장된 검증 성과와 재생 결과가 다릅니다. 새 분석으로 확인해 주세요.")
    result.update(capital=CAPITAL, fee=fee, candles=[
        [int(dt.timestamp()), *values] for dt, *values in df.iloc[start:].itertuples(name=None)])
    return result


def change(signal, rule, regime, breakout):
    if rule == "higher":
        return signal * 1.005
    if rule == "delay":
        return signal.rolling(2, min_periods=1).min()
    if rule == "wait":
        return signal.rolling(2, min_periods=1).max()
    if breakout:
        return signal.where(regime.shift(1).eq(True))
    # 보유 신호가 이어지는 동안에는 시장 하락만으로 청산하지 않는다.
    allowed = regime.eq(True).where(signal.diff().ne(0)).ffill()
    return signal.where(allowed.eq(True), 0.)


def compare(df, rf, regime, strategy, folds, fee, split, rule):
    signal = signals(df, strategy, folds)
    breakout = strategy.kind == "breakout"
    boundary = split - int(not breakout)
    signal.iloc[:boundary] = np.nan if breakout else 0.

    def metrics(s):
        returns, held, trades = replay(df, strategy, s, rf, fee)
        m = bt.metrics(returns[split:], rf[split:], held[split:], trades)
        return {k: m[k] for k in ("total_return", "max_drawdown", "trades")}
    return {"start": str(df.index[split].date()), "end": str(df.index[-1].date()),
            "base": metrics(signal), "trial": metrics(change(signal, rule, regime, breakout))}


async def coach(run, key, model, other_symbol, other):
    df, rf, regime, folds, fee = inputs(run, key)
    strategy = strategies.BY_KEY[key]
    start = df.index.get_loc(folds[0]["oos_start"])
    split = start + (len(df)-start)*2//3
    train = df.iloc[:split]
    train_folds = [fold for fold in folds if fold["oos_start"] <= str(train.index[-1].date())]
    sample = await asyncio.to_thread(ledger, train, strategy, signals(train, strategy, train_folds),
                                     rf[:split], fee, regime.iloc[:split], start)
    closed = [t for t in sample["trades"] if not t["open"]]
    if not closed:
        raise LookupError("앞 구간에 청산한 거래가 없어 개선 가설을 검증할 수 없습니다.")
    options = ["higher"] if strategy.kind == "breakout" else ["delay", "wait"]
    if regime.iloc[start-1:split].notna().all():
        options.append("market")
    stats = {"전략": strategy.label, "청산": len(closed), "손실": sum(t["profit"]<0 for t in closed),
             "SPY200일선이하진입": sum(t["regime"]=="200일선 이하" for t in closed),
             "SPY200일선이하손실": sum(t["regime"]=="200일선 이하" and t["profit"]<0 for t in closed),
             "진입연기비교가능": sum(t["delay"] is not None for t in closed),
             "진입연기시개선": sum((t["delay"] or 0)>0 for t in closed),
             "매도5일후상승": sum((t["after"][0] or 0)>0 for t in closed),
             "평균고점반납률": round(float(np.mean([t["giveback"] for t in closed])), 4),
             "후보": {k: RULES[k] for k in options}}
    rule = options[0]
    reason = "기본 가설로 비교했습니다. AI 응답을 사용할 수 없습니다."
    ai = False
    if model and model.enabled:
        try:
            choice = await asyncio.wait_for(model.generate("trade_review",
                "청산 통계에서 후보 하나를 선택하고 선택 근거와 한계를 한국어로 짧게 써라. 수익 예측이나 주문 지시는 금지한다.",
                json.dumps(stats, ensure_ascii=False), Hypothesis, max_tokens=900), 18)
            if choice.rule in options:
                rule, reason, ai = choice.rule, choice.reason, True
        except Exception as exc:
            logging.getLogger(__name__).warning("review coach unavailable: %s", type(exc).__name__)
    primary = await asyncio.to_thread(compare, df, rf, regime, strategy, folds, fee, split, rule)
    checks = [{"symbol": run["symbol"], **primary}]
    if other is not None:
        other = other.loc[:df.index[-1]]
        cut = other.index.searchsorted(df.index[split])
        if cut >= 200 and len(other)-cut >= 20:
            rates = pd.Series(rf, index=df.index).reindex(other.index, method="ffill").fillna(0)
            states = regime.reindex(other.index, method="ffill")
            secondary = await asyncio.to_thread(compare, other, rates.to_numpy(), states, strategy, folds, fee, cut, rule)
            checks.append({"symbol": other_symbol, **secondary})
    return {"ai": ai, "rule": rule, "label": RULES[rule], "reason": reason, "count": len(closed),
            "through": str(train.index[-1].date()), "checks": checks}
