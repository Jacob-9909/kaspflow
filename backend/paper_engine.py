"""포트폴리오 단위 가상 자동매매 엔진.

- 전략 연구실(research.py)에서 검증한 일봉 전략을 가상 계좌로 등록해 매일 장 마감 후 자동 실행한다.
- 시그널 계산은 배당·분할 조정가(scanner.history), 체결·원장 정산은 무조정가+기업행사(scanner.history(..., adjusted=False))를 쓴다.
- 판단은 t일 종가, 체결은 t+1일 시가(sell 먼저 정산 후 우선순위대로 buy).
- 손절·익절·트레일링 스톱도 t일 종가 기준으로 확인해 t+1일 시가에 청산하며, 청산 당일 재진입을 막는다.
- 최대 낙폭 한도(max_drawdown_pct) 초과 시 킬스위치가 계좌를 halted 상태로 전환하고 알림을 보낸다.
"""
from __future__ import annotations

import asyncio
import logging
import math
from datetime import date, datetime, time
from decimal import Decimal
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException, Query
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field, model_validator

router = APIRouter()
NY = ZoneInfo("America/New_York")
log = logging.getLogger("kaspflow.paper_engine")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.auto_account (
    id bigserial PRIMARY KEY,
    name text NOT NULL,
    strategy_id text NOT NULL,
    symbols jsonb NOT NULL,
    capital numeric NOT NULL CHECK (capital > 0),
    cap_pct numeric NOT NULL DEFAULT 100 CHECK (cap_pct > 0 AND cap_pct <= 100),
    fee_bps numeric NOT NULL DEFAULT 5 CHECK (fee_bps >= 0 AND fee_bps <= 500),
    slip_bps numeric NOT NULL DEFAULT 5 CHECK (slip_bps >= 0 AND slip_bps <= 500),
    stop_loss_pct numeric CHECK (stop_loss_pct IS NULL OR (stop_loss_pct > 0 AND stop_loss_pct < 100)),
    take_profit_pct numeric CHECK (take_profit_pct IS NULL OR take_profit_pct > 0),
    trailing_stop_pct numeric CHECK (trailing_stop_pct IS NULL OR (trailing_stop_pct > 0 AND trailing_stop_pct < 100)),
    max_drawdown_pct numeric CHECK (max_drawdown_pct IS NULL OR (max_drawdown_pct > 0 AND max_drawdown_pct < 100)),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'halted', 'archived')),
    halt_reason text,
    warning text,
    baseline jsonb,
    started timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS stock.auto_mark (
    account_id bigint NOT NULL REFERENCES stock.auto_account(id) ON DELETE CASCADE,
    day date NOT NULL,
    equity numeric NOT NULL,
    cash numeric NOT NULL,
    benchmark_equity numeric,
    spy_return double precision,
    drawdown double precision NOT NULL DEFAULT 0,
    state jsonb NOT NULL,
    PRIMARY KEY (account_id, day)
);
CREATE TABLE IF NOT EXISTS stock.auto_order (
    id bigserial PRIMARY KEY,
    account_id bigint NOT NULL REFERENCES stock.auto_account(id) ON DELETE CASCADE,
    signal_day date NOT NULL,
    fill_day date NOT NULL,
    symbol text NOT NULL,
    side text NOT NULL CHECK (side IN ('buy', 'sell', 'dividend', 'split')),
    status text NOT NULL CHECK (status IN ('filled', 'skipped')),
    qty numeric NOT NULL DEFAULT 0,
    open_px numeric,
    fill_px numeric,
    fee numeric NOT NULL DEFAULT 0,
    pnl numeric,
    reason text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (account_id, fill_day, symbol, side)
);
"""


def configure(db_getter):
    global _db
    _db = db_getter


Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9.-]{0,14}$")]


class CreateAccount(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, str_strip_whitespace=True)
    name: str = Field(min_length=1, max_length=80)
    strategy_id: str = Field(min_length=1, max_length=120)
    symbols: list[Symbol] = Field(min_length=1, max_length=20)
    capital: float = Field(default=10000, gt=0, le=1e10)
    cap_pct: float = Field(default=100, gt=0, le=100)
    fee_bps: float = Field(default=5, ge=0, le=500)
    slip_bps: float = Field(default=5, ge=0, le=500)
    stop_loss_pct: float | None = Field(default=None, gt=0, lt=100)
    take_profit_pct: float | None = Field(default=None, gt=0, le=1000)
    trailing_stop_pct: float | None = Field(default=None, gt=0, lt=100)
    max_drawdown_pct: float | None = Field(default=None, gt=0, lt=100)
    baseline: dict[str, Any] | None = None

    @model_validator(mode="after")
    def check_symbols(self):
        if len(set(self.symbols)) != len(self.symbols):
            raise ValueError("중복 종목을 제거해 주세요.")
        return self


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "paused"]


def _d(val) -> Decimal:
    return val if isinstance(val, Decimal) else Decimal(str(val))


def _f(val, digits: int = 6) -> float | None:
    if val is None:
        return None
    v = float(val)
    return round(v, digits) if math.isfinite(v) else None


def initial_state(capital) -> dict[str, Any]:
    cap = _d(capital)
    return {
        "cash": str(cap),
        "positions": {},
        "pending_orders": [],
        "benchmark": None,
        "peak_equity": str(cap),
        "spy_open": None,
    }


def _bar_dict(row) -> dict[str, float]:
    div = row.get("Dividends", 0.0) if hasattr(row, "get") else 0.0
    split = row.get("Stock Splits", 0.0) if hasattr(row, "get") else 0.0
    return {
        "open": float(row["Open"]),
        "high": float(row["High"]),
        "low": float(row["Low"]),
        "close": float(row["Close"]),
        "dividend": 0.0 if pd.isna(div) else float(div),
        "split": 0.0 if pd.isna(split) else float(split),
    }


def step_session(
    config: dict[str, Any],
    prior_state: dict[str, Any] | None,
    day: date,
    bars: dict[str, dict[str, float]],
    signals: dict[str, int | None],
    *,
    spy_bar: dict[str, float] | None = None,
    can_trade: bool = True,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None, str | None]:
    """단일 거래일 정산(순수 함수). (mark_record, order_events, kill_reason, warning) 반환."""
    capital = _d(config["capital"])
    symbols: list[str] = list(config["symbols"])
    cap_pct = _d(config.get("cap_pct", 100))
    fee_rate = _d(config.get("fee_bps", 5)) / Decimal(10_000)
    slip_rate = _d(config.get("slip_bps", 5)) / Decimal(10_000)
    sl = config.get("stop_loss_pct")
    tp = config.get("take_profit_pct")
    ts = config.get("trailing_stop_pct")
    max_dd = config.get("max_drawdown_pct")

    st = initial_state(capital) if prior_state is None else prior_state
    cash = _d(st["cash"])
    peak_equity = _d(st.get("peak_equity", capital))
    pending_in: list[dict[str, Any]] = [dict(o) for o in st.get("pending_orders", [])]
    positions: dict[str, dict[str, Any]] = {s: dict(p) for s, p in st.get("positions", {}).items()}
    benchmark: dict[str, Any] | None = (
        {"shares": dict(st["benchmark"]["shares"]), "residual": st["benchmark"]["residual"]}
        if st.get("benchmark") is not None else None
    )
    spy_open = _d(st["spy_open"]) if st.get("spy_open") is not None else None

    for s in symbols:
        if s not in bars:
            raise ValueError(f"{s} {day} 일봉 누락")
        b = bars[s]
        op, cl = _d(b["open"]), _d(b["close"])
        if not (op.is_finite() and cl.is_finite() and op > 0 and cl > 0):
            raise ValueError(f"{s} {day} 일봉 가격 오류")

    orders: list[dict[str, Any]] = []
    day_str = day.isoformat()

    # Step A: 기업행사 (분할 -> 배당)
    for s in symbols:
        b = bars[s]
        op = _d(b["open"])
        split_f = float(b.get("split") or 0.0)
        div_f = float(b.get("dividend") or 0.0)

        if split_f > 0:
            ratio = _d(split_f)
            if s in positions and int(positions[s]["qty"]) > 0:
                pos = positions[s]
                old_qty = int(pos["qty"])
                exact = Decimal(old_qty) * ratio
                new_qty = int(exact)
                cash_in_lieu = (exact - new_qty) * op
                cash += cash_in_lieu
                old_cost = _d(pos["cost_basis"])
                if new_qty > 0:
                    basis_kept = old_cost * (Decimal(new_qty) / exact)
                    pos["qty"] = new_qty
                    pos["cost_basis"] = str(basis_kept)
                    pos["avg_cost"] = str(basis_kept / new_qty)
                    pos["entry_px"] = str(_d(pos["entry_px"]) / ratio)
                    pos["high"] = str(_d(pos["high"]) / ratio)
                else:
                    del positions[s]
                orders.append(dict(
                    signal_day=day_str, fill_day=day_str, symbol=s, side="split", status="filled",
                    qty=new_qty - old_qty, open_px=_f(op), fill_px=_f(op), fee=0.0,
                    pnl=_f(cash_in_lieu) if cash_in_lieu else 0.0,
                    reason=f"액면분할 {split_f:g}:1",
                ))
            if benchmark is not None and int(benchmark["shares"].get(s, 0)) > 0:
                exact_b = Decimal(int(benchmark["shares"][s])) * ratio
                new_b = int(exact_b)
                benchmark["shares"][s] = new_b
                benchmark["residual"] = str(_d(benchmark["residual"]) + (exact_b - new_b) * op)

        if div_f > 0:
            div_d = _d(div_f)
            if s in positions and int(positions[s]["qty"]) > 0:
                q = int(positions[s]["qty"])
                amount = Decimal(q) * div_d
                cash += amount
                orders.append(dict(
                    signal_day=day_str, fill_day=day_str, symbol=s, side="dividend", status="filled",
                    qty=q, open_px=_f(op), fill_px=_f(div_d), fee=0.0, pnl=_f(amount),
                    reason=f"배당금 주당 ${div_f:.4f}",
                ))
            if benchmark is not None and int(benchmark["shares"].get(s, 0)) > 0:
                qb = int(benchmark["shares"][s])
                benchmark["residual"] = str(_d(benchmark["residual"]) + Decimal(qb) * div_d)

    # Step B: 전일 확정 주문 시가 체결 (sell -> buy)
    exited_today: set[str] = set()
    buy_unit = (Decimal(1) + slip_rate) * (Decimal(1) + fee_rate)
    if can_trade:
        if benchmark is None:
            per_sym = capital / Decimal(len(symbols))
            b_shares: dict[str, int] = {}
            residual = capital
            for s in symbols:
                op = _d(bars[s]["open"])
                unit = op * buy_unit
                q = int(per_sym // unit)
                b_shares[s] = q
                residual -= Decimal(q) * unit
            benchmark = {"shares": b_shares, "residual": str(residual)}
            if spy_bar is not None and spy_bar["open"] > 0:
                spy_open = _d(spy_bar["open"])

        # 1) 매도 먼저 실행
        for o in pending_in:
            if o["side"] != "sell":
                continue
            s = o["symbol"]
            if s not in positions:
                continue
            pos = positions.pop(s)
            q = int(pos["qty"])
            op = _d(bars[s]["open"])
            fill_px = op * (Decimal(1) - slip_rate)
            gross = Decimal(q) * fill_px
            fee = gross * fee_rate
            proceeds = gross - fee
            cost_basis = _d(pos["cost_basis"])
            pnl = proceeds - cost_basis
            cash += proceeds
            exited_today.add(s)
            orders.append(dict(
                signal_day=o["signal_day"], fill_day=day_str, symbol=s, side="sell", status="filled",
                qty=q, open_px=_f(op), fill_px=_f(fill_px), fee=_f(fee), pnl=_f(pnl),
                reason=o.get("reason", "전략 청산 신호"),
            ))

        # 2) 매수 우선순위대로 실행
        open_equity = cash + sum(Decimal(int(p["qty"])) * _d(bars[s]["open"]) for s, p in positions.items())
        budget = open_equity * cap_pct / Decimal(100)
        pending_buys = {o["symbol"]: o for o in pending_in if o["side"] == "buy"}
        for s in symbols:
            if s not in pending_buys or s in positions or s in exited_today:
                continue
            o = pending_buys[s]
            op = _d(bars[s]["open"])
            fill_px = op * (Decimal(1) + slip_rate)
            unit = fill_px * (Decimal(1) + fee_rate)
            avail = min(cash, budget)
            q = int(avail // unit)
            if q >= 1:
                gross = Decimal(q) * fill_px
                fee = gross * fee_rate
                cost = gross + fee
                cash -= cost
                positions[s] = {
                    "qty": q,
                    "cost_basis": str(cost),
                    "avg_cost": str(cost / Decimal(q)),
                    "entry_px": str(op),
                    "entry_day": day_str,
                    "high": str(op),
                    "close": str(op),
                    "market_value": str(Decimal(q) * op),
                }
                orders.append(dict(
                    signal_day=o["signal_day"], fill_day=day_str, symbol=s, side="buy", status="filled",
                    qty=q, open_px=_f(op), fill_px=_f(fill_px), fee=_f(fee), pnl=None,
                    reason=o.get("reason", "전략 진입 신호"),
                ))
            else:
                skip_reason = "배분 한도 부족" if budget < unit else "현금 부족"
                orders.append(dict(
                    signal_day=o["signal_day"], fill_day=day_str, symbol=s, side="buy", status="skipped",
                    qty=0, open_px=_f(op), fill_px=None, fee=0.0, pnl=None,
                    reason=skip_reason,
                ))

    # Step C: 종가 평가 및 킬스위치 점검
    invested = Decimal(0)
    for s, pos in positions.items():
        b = bars[s]
        cl = _d(b["close"])
        hi = _d(b["high"])
        pos["high"] = str(max(_d(pos["high"]), hi))
        pos["close"] = str(cl)
        mv = Decimal(int(pos["qty"])) * cl
        pos["market_value"] = str(mv)
        invested += mv

    equity = cash + invested
    peak_equity = max(peak_equity, equity)
    drawdown = float(equity / peak_equity - Decimal(1)) if peak_equity > 0 else 0.0

    benchmark_equity: Decimal | None = None
    if benchmark is not None:
        b_val = _d(benchmark["residual"]) + sum(
            Decimal(int(q)) * _d(bars[s]["close"]) for s, q in benchmark["shares"].items()
        )
        benchmark_equity = b_val

    spy_return: float | None = None
    if spy_open is not None and spy_open > 0 and spy_bar is not None and spy_bar["close"] > 0:
        spy_return = round(float(_d(spy_bar["close"]) / spy_open - Decimal(1)), 6)

    kill_reason: str | None = None
    if max_dd is not None and drawdown <= -float(max_dd) / 100.0:
        kill_reason = f"최대 낙폭 한도 초과 ({drawdown * 100:.2f}% <= -{float(max_dd):g}%)"

    # Step D: 다음 시가 예정 주문 생성
    pending_out: list[dict[str, Any]] = []
    missing_syms: list[str] = []
    if kill_reason is None:
        for s in symbols:
            sig = signals.get(s)
            if s in positions:
                pos = positions[s]
                cl = float(bars[s]["close"])
                entry_px = float(pos["entry_px"])
                hi = float(pos["high"])
                if sl is not None and cl <= entry_px * (1 - float(sl) / 100.0):
                    pending_out.append(dict(symbol=s, side="sell", signal_day=day_str, reason=f"손절 기준 이탈 (-{float(sl):g}%)"))
                elif tp is not None and cl >= entry_px * (1 + float(tp) / 100.0):
                    pending_out.append(dict(symbol=s, side="sell", signal_day=day_str, reason=f"목표 수익 도달 (+{float(tp):g}%)"))
                elif ts is not None and cl <= hi * (1 - float(ts) / 100.0):
                    pending_out.append(dict(symbol=s, side="sell", signal_day=day_str, reason=f"트레일링 스톱 이탈 (-{float(ts):g}%)"))
                elif sig == 0:
                    pending_out.append(dict(symbol=s, side="sell", signal_day=day_str, reason="전략 청산 신호"))
                elif sig is None:
                    missing_syms.append(s)
            else:
                if sig == 1:
                    pending_out.append(dict(symbol=s, side="buy", signal_day=day_str, reason="전략 진입 신호"))
                elif sig is None:
                    missing_syms.append(s)

    warning = f"최신 재무 자료 부족으로 다음 체결 보류: {', '.join(missing_syms)}" if missing_syms else None
    new_state = {
        "cash": str(cash),
        "positions": positions,
        "pending_orders": pending_out,
        "benchmark": benchmark,
        "peak_equity": str(peak_equity),
        "spy_open": str(spy_open) if spy_open is not None else None,
        "closes": {s: str(_d(bars[s]["close"])) for s in symbols},
    }
    mark = {
        "day": day,
        "equity": equity,
        "cash": cash,
        "benchmark_equity": benchmark_equity,
        "spy_return": spy_return,
        "drawdown": round(drawdown, 6),
        "state": new_state,
    }
    return mark, orders, kill_reason, warning


def _account_row(row) -> dict[str, Any]:
    return {
        "id": row[0],
        "name": row[1],
        "strategy_id": row[2],
        "symbols": list(row[3]),
        "capital": float(row[4]),
        "cap_pct": float(row[5]),
        "fee_bps": float(row[6]),
        "slip_bps": float(row[7]),
        "stop_loss_pct": float(row[8]) if row[8] is not None else None,
        "take_profit_pct": float(row[9]) if row[9] is not None else None,
        "trailing_stop_pct": float(row[10]) if row[10] is not None else None,
        "max_drawdown_pct": float(row[11]) if row[11] is not None else None,
        "status": row[12],
        "halt_reason": row[13],
        "warning": row[14],
        "baseline": row[15],
        "started": row[16],
        "updated_at": row[17],
    }


_ACCOUNT_COLS = (
    "id, name, strategy_id, symbols, capital, cap_pct, fee_bps, slip_bps, "
    "stop_loss_pct, take_profit_pct, trailing_stop_pct, max_drawdown_pct, "
    "status, halt_reason, warning, baseline, started, updated_at"
)


def settle_account(db, account: dict[str, Any]) -> dict[str, Any]:
    """단일 계좌의 누락 거래일을 순차 정산한다."""
    import research
    import scanner

    aid = account["id"]
    if account["status"] != "active":
        return {"settled": 0, "status": account["status"]}

    with db.pool.connection() as c:
        prev_row = c.execute(
            "SELECT day, state FROM stock.auto_mark WHERE account_id=%s ORDER BY day DESC LIMIT 1",
            (aid,),
        ).fetchone()
    prev_day, prev_state = (prev_row[0], prev_row[1]) if prev_row else (None, None)
    last = scanner.last_session()
    if prev_day == last:
        return {"settled": 0, "status": "active"}

    symbols: list[str] = account["symbols"]
    started: datetime = account["started"]
    start_day = prev_day
    if start_day is None:
        s_date = min(started.astimezone(NY).date(), last)
        sess = scanner.CALENDAR.date_to_session(s_date, direction="previous")
        if sess.date() == started.astimezone(NY).date():
            sess = scanner.CALENDAR.previous_session(sess)
        start_day = sess.date()
    sessions = scanner.CALENDAR.sessions_in_range(start_day, last)
    todo_days = [s.date() for s in sessions if prev_day is None or s.date() > prev_day]
    if not todo_days:
        return {"settled": 0, "status": "active"}

    try:
        adj_frames: dict[str, pd.DataFrame] = {}
        raw_frames: dict[str, pd.DataFrame] = {}
        sig_series: dict[str, pd.Series] = {}
        for s in symbols:
            df_adj = scanner.history(db, s)
            df_raw = scanner.history(db, s, adjusted=False)
            if df_adj is None or df_adj.empty or df_adj.index[-1].date() != last:
                raise ValueError(f"{s} 최신 확정 일봉(조정가) 대기 중")
            if df_raw is None or df_raw.empty or df_raw.index[-1].date() != last:
                raise ValueError(f"{s} 최신 확정 일봉(무조정) 대기 중")
            if not sessions.isin(df_adj.index).all() or not sessions.isin(df_raw.index).all():
                raise ValueError(f"{s} 일봉 누락으로 정산 보류")
            if prev_state and (prev_closes := prev_state.get("closes")) and s in prev_closes:
                prev_cl = float(prev_closes[s])
                cur_cl = float(df_raw.loc[str(prev_day), "Close"])
                if abs(cur_cl / prev_cl - 1) > 1e-4:
                    raise ValueError(f"{s} 이전 무조정 종가 불일치로 정산 보류")
            raw_sig = research.signal(db, account["strategy_id"], df_adj, symbol=s)
            sig_series[s] = raw_sig.reindex(df_raw.index) if isinstance(raw_sig, pd.Series) else pd.Series(raw_sig, index=df_raw.index)
            adj_frames[s] = df_adj
            raw_frames[s] = df_raw

        spy_raw = None
        try:
            spy_df = scanner.history(db, "SPY", adjusted=False)
            if spy_df is not None and not spy_df.empty:
                spy_raw = spy_df
        except Exception:
            log.warning("SPY 벤치마크 시세 조회 실패 (계좌 %s)", aid)

        new_marks: list[dict[str, Any]] = []
        all_orders: list[dict[str, Any]] = []
        state = prev_state
        kill_reason: str | None = None
        warning: str | None = None

        for d in todo_days:
            bars = {s: _bar_dict(raw_frames[s].loc[str(d)]) for s in symbols}
            signals = {
                s: (None if pd.isna(v) else int(v))
                for s in symbols
                for v in [sig_series[s].loc[str(d)]]
            }
            spy_bar = None
            if spy_raw is not None and str(d) in spy_raw.index:
                spy_bar = _bar_dict(spy_raw.loc[str(d)])
            can_trade = datetime.combine(d, time(9, 30), NY) > started
            mark, day_orders, kill_reason, warning = step_session(
                account, state, d, bars, signals, spy_bar=spy_bar, can_trade=can_trade,
            )
            new_marks.append(mark)
            all_orders.extend(day_orders)
            state = mark["state"]
            if kill_reason is not None:
                break

        new_status = "halted" if kill_reason else "active"
        with db.pool.connection() as c, c.transaction():
            for m in new_marks:
                c.execute(
                    """INSERT INTO stock.auto_mark(account_id, day, equity, cash, benchmark_equity, spy_return, drawdown, state)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (account_id, day) DO NOTHING""",
                    (aid, m["day"], m["equity"], m["cash"], m["benchmark_equity"],
                     m["spy_return"], m["drawdown"], Jsonb(m["state"])),
                )
            for o in all_orders:
                c.execute(
                    """INSERT INTO stock.auto_order(account_id, signal_day, fill_day, symbol, side, status, qty, open_px, fill_px, fee, pnl, reason)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (account_id, fill_day, symbol, side) DO NOTHING""",
                    (aid, o["signal_day"], o["fill_day"], o["symbol"], o["side"], o["status"],
                     o["qty"], o["open_px"], o["fill_px"], o["fee"], o["pnl"], o["reason"]),
                )
            c.execute(
                """UPDATE stock.auto_account SET status=%s, halt_reason=%s, warning=%s, updated_at=now()
                WHERE id=%s""",
                (new_status, kill_reason, warning, aid),
            )

        if kill_reason:
            scanner.notify(db, f"킬스위치 정지 · {account['name']}", kill_reason)
        elif any(o["side"] in ("buy", "sell") and o["status"] == "filled" for o in all_orders):
            lines = [
                f"{o['fill_day']} {o['symbol']} {'매수' if o['side'] == 'buy' else '매도'} {o['qty']}주 @ ${o['fill_px']:.2f}"
                for o in all_orders if o["side"] in ("buy", "sell") and o["status"] == "filled"
            ]
            scanner.notify(db, f"가상 자동매매 체결 · {account['name']}", "\n".join(lines[:10]))

        return {"settled": len(new_marks), "orders": len(all_orders), "status": new_status, "halt_reason": kill_reason}
    except Exception as exc:
        msg = str(exc) if isinstance(exc, ValueError) else "정산 오류로 보류"
        if isinstance(exc, ValueError):
            log.warning("자동매매 계좌 %s: %s", aid, msg)
        else:
            log.exception("자동매매 계좌 %s 정산 실패", aid)
        if msg != account.get("warning"):
            with db.pool.connection() as c:
                c.execute("UPDATE stock.auto_account SET warning=%s, updated_at=now() WHERE id=%s", (msg, aid))
            if not isinstance(exc, ValueError):
                scanner.notify(db, f"가상 자동매매 정산 오류 · {account['name']}", msg)
        return {"settled": 0, "status": account["status"], "warning": msg}


def settle_all(db) -> list[dict[str, Any]]:
    with db.pool.connection() as c:
        rows = c.execute(f"SELECT {_ACCOUNT_COLS} FROM stock.auto_account WHERE status='active' ORDER BY id").fetchall()
    return [settle_account(db, _account_row(r)) for r in rows]


async def loop():
    while True:
        try:
            await asyncio.to_thread(settle_all, _db())
        except Exception:
            log.exception("가상 자동매매 정산 재시도 대기")
        await asyncio.sleep(300)


def _live_summary(account: dict[str, Any], last_mark, days_count: int, order_stats: tuple, label: str) -> dict[str, Any]:
    capital = account["capital"]
    total_orders, closed_sells, win_sells = order_stats
    if last_mark:
        day, equity, cash, bh_eq, spy_ret, dd, state = last_mark
        equity_f = float(equity)
        cash_f = float(cash)
        live_ret = equity_f / capital - 1.0
        live_cagr = (equity_f / capital) ** (252 / max(days_count, 1)) - 1.0 if days_count >= 20 and equity_f > 0 else None
        bh_ret = float(bh_eq) / capital - 1.0 if bh_eq is not None else None
        vs_bh = live_ret - bh_ret if bh_ret is not None else None
        vs_spy = live_ret - spy_ret if spy_ret is not None else None
        open_positions = len(state.get("positions", {}))
        pending_count = len(state.get("pending_orders", []))
        last_day = day.isoformat()
        live_mdd = float(dd)
    else:
        equity_f = cash_f = capital
        live_ret = live_cagr = bh_ret = vs_bh = vs_spy = spy_ret = None
        open_positions = pending_count = 0
        last_day = None
        live_mdd = 0.0
    win_rate = (win_sells / closed_sells) if closed_sells > 0 else None
    return {
        **{k: v for k, v in account.items() if k not in ("started", "updated_at")},
        "strategy_label": label,
        "started": account["started"].astimezone(NY).date().isoformat(),
        "last_day": last_day,
        "days_elapsed": days_count,
        "equity": round(equity_f, 2),
        "cash": round(cash_f, 2),
        "live_ret": _f(live_ret, 6),
        "live_cagr": _f(live_cagr, 6),
        "live_mdd": _f(live_mdd, 6),
        "benchmark_ret": _f(bh_ret, 6),
        "vs_bh": _f(vs_bh, 6),
        "spy_ret": _f(spy_ret, 6),
        "vs_spy": _f(vs_spy, 6),
        "trades": int(total_orders),
        "closed_sells": int(closed_sells),
        "live_win_rate": _f(win_rate, 4),
        "open_positions": open_positions,
        "pending_count": pending_count,
    }


def _detail(db, aid: int) -> dict[str, Any]:
    import research
    labels = {s["id"]: s["label"] for s in research.catalog(db)}
    with db.pool.connection() as c:
        row = c.execute(f"SELECT {_ACCOUNT_COLS} FROM stock.auto_account WHERE id=%s", (aid,)).fetchone()
        if not row:
            raise HTTPException(404, "가상 계좌를 찾을 수 없습니다.")
        account = _account_row(row)
        marks = c.execute(
            """SELECT day, equity, cash, benchmark_equity, spy_return, drawdown, state
            FROM stock.auto_mark WHERE account_id=%s ORDER BY day""",
            (aid,),
        ).fetchall()
        orders = c.execute(
            """SELECT id, signal_day, fill_day, symbol, side, status, qty, open_px, fill_px, fee, pnl, reason
            FROM stock.auto_order WHERE account_id=%s ORDER BY fill_day DESC, id DESC LIMIT 200""",
            (aid,),
        ).fetchall()
    total_fills = sum(1 for o in orders if o[4] in ("buy", "sell") and o[5] == "filled")
    closed_sells = sum(1 for o in orders if o[4] == "sell" and o[5] == "filled")
    win_sells = sum(1 for o in orders if o[4] == "sell" and o[5] == "filled" and o[10] is not None and float(o[10]) > 0)
    last_mark = marks[-1] if marks else None
    summary = _live_summary(account, last_mark, len(marks), (total_fills, closed_sells, win_sells),
                            labels.get(account["strategy_id"], account["strategy_id"]))
    curve = [
        {
            "day": m[0].isoformat(),
            "equity": _f(m[1], 2),
            "cash": _f(m[2], 2),
            "benchmark_equity": _f(m[3], 2),
            "spy_return": _f(m[4], 6),
            "drawdown": _f(m[5], 6),
        }
        for m in marks
    ]
    positions_out = []
    pending_out = []
    if last_mark:
        state = last_mark[6]
        pending_out = state.get("pending_orders", [])
        sl, tp, ts = account["stop_loss_pct"], account["take_profit_pct"], account["trailing_stop_pct"]
        for sym, pos in sorted(state.get("positions", {}).items()):
            q = int(pos["qty"])
            avg_cost = float(pos["avg_cost"])
            entry_px = float(pos["entry_px"])
            close_px = float(pos["close"])
            hi = float(pos["high"])
            cost_basis = float(pos["cost_basis"])
            mv = float(pos["market_value"])
            unrealized = mv - cost_basis
            positions_out.append({
                "symbol": sym,
                "qty": q,
                "avg_cost": _f(avg_cost, 4),
                "entry_px": _f(entry_px, 4),
                "entry_day": pos.get("entry_day"),
                "close": _f(close_px, 4),
                "high": _f(hi, 4),
                "market_value": _f(mv, 2),
                "unrealized": _f(unrealized, 2),
                "unrealized_pct": _f(unrealized / cost_basis if cost_basis > 0 else None, 6),
                "stop_px": _f(entry_px * (1 - sl / 100.0), 4) if sl is not None else None,
                "target_px": _f(entry_px * (1 + tp / 100.0), 4) if tp is not None else None,
                "trailing_px": _f(hi * (1 - ts / 100.0), 4) if ts is not None else None,
            })
    orders_out = [
        {
            "id": o[0],
            "signal_day": o[1].isoformat(),
            "fill_day": o[2].isoformat(),
            "symbol": o[3],
            "side": o[4],
            "status": o[5],
            "qty": float(o[6]),
            "open_px": _f(o[7], 4),
            "fill_px": _f(o[8], 4),
            "fee": _f(o[9], 4),
            "pnl": _f(o[10], 2),
            "reason": o[11],
        }
        for o in orders
    ]
    live_mdd_all = min((float(m[5]) for m in marks), default=0.0)
    summary["live_mdd"] = _f(live_mdd_all, 6)
    return {
        "account": summary,
        "marks": curve,
        "positions": positions_out,
        "pending_orders": pending_out,
        "orders": orders_out,
    }


@router.get("/auto/accounts")
def list_accounts(include_archived: bool = Query(False)):
    import research
    db = _db()
    labels = {s["id"]: s["label"] for s in research.catalog(db)}
    where = "" if include_archived else "WHERE a.status != 'archived'"
    with db.pool.connection() as c:
        rows = c.execute(f"SELECT {_ACCOUNT_COLS} FROM stock.auto_account a {where} ORDER BY a.id DESC").fetchall()
        out = []
        for r in rows:
            account = _account_row(r)
            aid = account["id"]
            last_mark = c.execute(
                """SELECT day, equity, cash, benchmark_equity, spy_return, drawdown, state
                FROM stock.auto_mark WHERE account_id=%s ORDER BY day DESC LIMIT 1""",
                (aid,),
            ).fetchone()
            days_count, min_dd = c.execute(
                "SELECT count(*), COALESCE(min(drawdown), 0) FROM stock.auto_mark WHERE account_id=%s",
                (aid,),
            ).fetchone()
            stats = c.execute(
                """SELECT
                    count(*) FILTER (WHERE side IN ('buy','sell') AND status='filled'),
                    count(*) FILTER (WHERE side='sell' AND status='filled'),
                    count(*) FILTER (WHERE side='sell' AND status='filled' AND pnl > 0)
                FROM stock.auto_order WHERE account_id=%s""",
                (aid,),
            ).fetchone()
            summary = _live_summary(account, last_mark, int(days_count), stats,
                                    labels.get(account["strategy_id"], account["strategy_id"]))
            summary["live_mdd"] = _f(min_dd, 6)
            out.append(summary)
    return {"accounts": out}


@router.post("/auto/accounts")
def create_account(body: CreateAccount):
    import research
    db = _db()
    items = research.catalog(db)
    strategy = next((s for s in items if s["id"] == body.strategy_id), None)
    if not strategy or strategy["kind"] != "position":
        raise HTTPException(422, "일봉 종가 기반 전략만 가상 자동매매에 등록할 수 있습니다.")
    with db.pool.connection() as c:
        row = c.execute(
            f"""INSERT INTO stock.auto_account(
                name, strategy_id, symbols, capital, cap_pct, fee_bps, slip_bps,
                stop_loss_pct, take_profit_pct, trailing_stop_pct, max_drawdown_pct, baseline
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING {_ACCOUNT_COLS}""",
            (body.name, body.strategy_id, Jsonb(body.symbols), body.capital, body.cap_pct,
             body.fee_bps, body.slip_bps, body.stop_loss_pct, body.take_profit_pct,
             body.trailing_stop_pct, body.max_drawdown_pct, Jsonb(body.baseline) if body.baseline is not None else None),
        ).fetchone()
    account = _account_row(row)
    try:
        settle_account(db, account)
    except Exception:
        log.warning("신규 자동매매 계좌 초기 정산 건너뜀 (id=%s)", account["id"], exc_info=True)
    return _detail(db, account["id"])


@router.get("/auto/accounts/{account_id}")
def get_account(account_id: int):
    return _detail(_db(), account_id)


@router.post("/auto/accounts/{account_id}/settle")
def trigger_settle(account_id: int):
    db = _db()
    with db.pool.connection() as c:
        row = c.execute(f"SELECT {_ACCOUNT_COLS} FROM stock.auto_account WHERE id=%s", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "가상 계좌를 찾을 수 없습니다.")
    account = _account_row(row)
    if account["status"] != "active":
        raise HTTPException(409, "운용 중인 계좌만 정산할 수 있습니다.")
    settle_account(db, account)
    return _detail(db, account_id)


@router.post("/auto/accounts/{account_id}/status")
def update_status(account_id: int, body: StatusUpdate):
    db = _db()
    with db.pool.connection() as c:
        if body.status == "active":
            row = c.execute(
                "UPDATE stock.auto_account SET status='active', halt_reason=NULL, updated_at=now() WHERE id=%s RETURNING id",
                (account_id,),
            ).fetchone()
        else:
            row = c.execute(
                "UPDATE stock.auto_account SET status='paused', updated_at=now() WHERE id=%s RETURNING id",
                (account_id,),
            ).fetchone()
    if not row:
        raise HTTPException(404, "가상 계좌를 찾을 수 없습니다.")
    return _detail(db, account_id)


@router.delete("/auto/accounts/{account_id}")
def delete_account(account_id: int):
    with _db().pool.connection() as c:
        row = c.execute("DELETE FROM stock.auto_account WHERE id=%s RETURNING id", (account_id,)).fetchone()
    if not row:
        raise HTTPException(404, "가상 계좌를 찾을 수 없습니다.")
    return {"ok": True, "id": account_id}
