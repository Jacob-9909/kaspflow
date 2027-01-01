"""완전 자동(Zero-Click) 가상 주식 자동매매 엔진.

사용자 클릭 없이:
1) 시장 유니버스(최신 지수 스캔 + 핵심 대형주 + 방어 ETF)에서 매일 종목을 자동 선별하고
2) 4개 전략 봇이 각각 독립 가상 원금($100,000)으로
   - ATR 변동성 기반 포지션 사이징
   - 섹터 분산 제한 & 최대 종목 수 제한
   - 자동 손절(SL) / 익절(TP) / 트레일링 스톱(활성화 후 상향 전용) / 타임스톱
   - 시장 국면(Risk-On / 주의 / Risk-Off) 필터 & 포트폴리오 MDD 킬스위치
   규칙을 적용해 장 마감 후 자동 정산·체결한다.
3) 동일한 엔진으로 최근 3년(756거래일) 자동 백테스트(후반 1년 OOS 포함)를 주기 갱신해
   현실 시간 가상 운용 수익률과 나란히 검증한다.
"""
from __future__ import annotations

import asyncio
import gc
import logging
import math
import threading
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

import indicators as ta

router = APIRouter()
NY = ZoneInfo("America/New_York")
log = logging.getLogger("kaspflow.autopilot")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.autopilot_meta (
    key text PRIMARY KEY,
    value jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS stock.autopilot_bot (
    id bigserial PRIMARY KEY,
    key text UNIQUE NOT NULL,
    name text NOT NULL,
    description text NOT NULL,
    capital numeric NOT NULL DEFAULT 100000 CHECK (capital > 0),
    config jsonb NOT NULL,
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'halted')),
    halt_reason text,
    warning text,
    backtest_summary jsonb,
    backtest_curve jsonb,
    backtest_updated_at timestamptz,
    started timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS stock.autopilot_mark (
    bot_id bigint NOT NULL REFERENCES stock.autopilot_bot(id) ON DELETE CASCADE,
    day date NOT NULL,
    equity numeric NOT NULL,
    cash numeric NOT NULL,
    spy_return double precision,
    qqq_return double precision,
    drawdown double precision NOT NULL DEFAULT 0,
    regime text NOT NULL DEFAULT 'neutral',
    state jsonb NOT NULL,
    PRIMARY KEY (bot_id, day)
);
CREATE TABLE IF NOT EXISTS stock.autopilot_order (
    id bigserial PRIMARY KEY,
    bot_id bigint NOT NULL REFERENCES stock.autopilot_bot(id) ON DELETE CASCADE,
    signal_day date NOT NULL,
    fill_day date NOT NULL,
    symbol text NOT NULL,
    side text NOT NULL CHECK (side IN ('buy', 'sell', 'dividend', 'split')),
    exit_kind text,
    status text NOT NULL CHECK (status IN ('filled', 'skipped')),
    qty numeric NOT NULL DEFAULT 0,
    open_px numeric,
    fill_px numeric,
    fee numeric NOT NULL DEFAULT 0,
    pnl numeric,
    pnl_pct double precision,
    reason text NOT NULL DEFAULT '',
    score_detail jsonb,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (bot_id, fill_day, symbol, side)
);
CREATE TABLE IF NOT EXISTS stock.autopilot_run (
    id bigserial PRIMARY KEY,
    started_at timestamptz NOT NULL DEFAULT now(),
    finished_at timestamptz,
    session_day date,
    universe_size integer NOT NULL DEFAULT 0,
    regime text,
    bots_settled integer NOT NULL DEFAULT 0,
    orders_filled integer NOT NULL DEFAULT 0,
    error text
);
"""

CORE_UNIVERSE: dict[str, str] = {
    "AAPL": "Information Technology", "MSFT": "Information Technology", "NVDA": "Information Technology",
    "AVGO": "Information Technology", "ORCL": "Information Technology", "CRM": "Information Technology",
    "ADBE": "Information Technology", "AMD": "Information Technology",
    "GOOGL": "Communication Services", "META": "Communication Services", "NFLX": "Communication Services",
    "AMZN": "Consumer Discretionary", "TSLA": "Consumer Discretionary", "HD": "Consumer Discretionary",
    "MCD": "Consumer Discretionary", "NKE": "Consumer Discretionary", "COST": "Consumer Staples",
    "JPM": "Financials", "V": "Financials", "MA": "Financials", "BAC": "Financials",
    "GS": "Financials", "BRK-B": "Financials",
    "LLY": "Health Care", "UNH": "Health Care", "JNJ": "Health Care", "ABBV": "Health Care", "MRK": "Health Care",
    "CAT": "Industrials", "GE": "Industrials", "HON": "Industrials", "UNP": "Industrials", "LMT": "Industrials",
    "XOM": "Energy", "CVX": "Energy", "COP": "Energy",
    "WMT": "Consumer Staples", "PG": "Consumer Staples", "KO": "Consumer Staples",
    "NEE": "Utilities",
}
DEFENSIVE_ETFS: dict[str, str] = {
    "GLD": "Defensive", "TLT": "Defensive", "XLP": "Consumer Defensive", "XLU": "Utilities",
}
BENCHMARKS = ("SPY", "QQQ")
MIN_DOLLAR_VOL = 20_000_000.0
MIN_PRICE = 5.0
BACKTEST_MAX_SYMS = 60
BACKTEST_DAYS = 756
BACKTEST_EVERY_DAYS = 7
INTRADAY_CHECKPOINTS = ("09:35", "10:45", "11:55", "13:05", "14:15", "15:25")
INTRADAY_DROP_ALERT_PCT = -3.0
INTRADAY_ALERT_COOLDOWN_MIN = 60

PRESETS: dict[str, dict[str, Any]] = {
    "momentum_leader": {
        "name": "추세 모멘텀 리더",
        "description": "정배열 상승 주도주를 상대강도·저변동성·재무 보너스로 자동 선별. Risk-Off에서는 신규 진입 중단 및 트레일링 강화.",
        "capital": 100000.0,
        "config": {
            "max_positions": 5, "max_per_sector": 2, "max_weight_pct": 25.0, "risk_per_trade_pct": 1.5,
            "sl_atr_mult": 2.5, "sl_hard_pct": 8.0, "tp_atr_mult": 5.0, "tp_hard_pct": 25.0,
            "trail_activate_pct": 6.0, "trail_atr_mult": 2.2, "time_stop_days": 30, "time_stop_min_ret": 2.0,
            "max_drawdown_pct": 15.0, "fee_bps": 5.0, "slip_bps": 5.0, "rebalance_days": 1, "use_fundamentals": False,
        },
    },
    "pullback_swing": {
        "name": "상승추세 눌림목 스윙",
        "description": "장기 상승추세 중 단기 과매도 눌림목 종목을 자동 포착해 짧은 익절·손절·타임스톱으로 회전.",
        "capital": 100000.0,
        "config": {
            "max_positions": 6, "max_per_sector": 2, "max_weight_pct": 20.0, "risk_per_trade_pct": 1.2,
            "sl_atr_mult": 2.0, "sl_hard_pct": 6.0, "tp_atr_mult": 3.5, "tp_hard_pct": 15.0,
            "trail_activate_pct": 4.0, "trail_atr_mult": 1.8, "time_stop_days": 15, "time_stop_min_ret": 1.0,
            "max_drawdown_pct": 12.0, "fee_bps": 5.0, "slip_bps": 5.0, "rebalance_days": 1, "use_fundamentals": False,
        },
    },
    "quality_compounder": {
        "name": "우량 성장 추세",
        "description": "SEC EDGAR 공시 시점 매출·EPS 성장과 순이익 흑자를 만족하는 저변동성 추세 종목을 중기 보유.",
        "capital": 100000.0,
        "config": {
            "max_positions": 6, "max_per_sector": 2, "max_weight_pct": 20.0, "risk_per_trade_pct": 1.5,
            "sl_atr_mult": 3.0, "sl_hard_pct": 10.0, "tp_atr_mult": 6.0, "tp_hard_pct": 30.0,
            "trail_activate_pct": 10.0, "trail_atr_mult": 3.0, "time_stop_days": 60, "time_stop_min_ret": 3.0,
            "max_drawdown_pct": 15.0, "fee_bps": 5.0, "slip_bps": 5.0, "rebalance_days": 5, "use_fundamentals": True,
        },
    },
    "defensive_rotation": {
        "name": "국면 적응형 로테이션",
        "description": "상승장(Risk-On)엔 위험조정 모멘텀 상위 주식, 하락장(Risk-Off)엔 GLD·TLT·XLP·XLU 방어 자산으로 자동 전환.",
        "capital": 100000.0,
        "config": {
            "max_positions": 5, "max_per_sector": 2, "max_weight_pct": 25.0, "risk_per_trade_pct": 1.2,
            "sl_atr_mult": 2.0, "sl_hard_pct": 7.0, "tp_atr_mult": 4.5, "tp_hard_pct": 20.0,
            "trail_activate_pct": 5.0, "trail_atr_mult": 2.0, "time_stop_days": 25, "time_stop_min_ret": 1.5,
            "max_drawdown_pct": 10.0, "fee_bps": 5.0, "slip_bps": 5.0, "rebalance_days": 1, "use_fundamentals": False,
        },
    },
    "ai_hybrid_leader": {
        "name": "AI 하이브리드 모멘텀 (GPT-5.4-mini)",
        "description": "계량 엔진이 1차 선별한 상승 주도주를 GPT-5.4-mini가 뉴스·실적·공시·포트폴리오 상관관계까지 심의해 진입 승인·거부·비중 조절·보유 감시를 수행.",
        "capital": 100000.0,
        "config": {
            "max_positions": 5, "max_per_sector": 2, "max_weight_pct": 25.0, "risk_per_trade_pct": 1.5,
            "sl_atr_mult": 2.5, "sl_hard_pct": 8.0, "tp_atr_mult": 5.0, "tp_hard_pct": 25.0,
            "trail_activate_pct": 6.0, "trail_atr_mult": 2.2, "time_stop_days": 30, "time_stop_min_ret": 2.0,
            "max_drawdown_pct": 15.0, "fee_bps": 5.0, "slip_bps": 5.0, "rebalance_days": 1,
            "use_fundamentals": True, "use_ai": True,
        },
    },
}

_lock = threading.Lock()
_state_info: dict[str, Any] = {
    "running": False,
    "last_run": None,
    "last_error": None,
    "last_intraday_run": None,
    "market_open": False,
    "intraday_session": None,
    "completed_checkpoints": [],
    "next_checkpoint": INTRADAY_CHECKPOINTS[0],
}


def configure(db_getter):
    global _db
    _db = db_getter


def health_info() -> dict[str, Any]:
    return dict(_state_info)


class StatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["active", "paused"]


def _d(val) -> Decimal:
    return val if isinstance(val, Decimal) else Decimal(str(val))


def _f(val, digits: int = 6) -> float | None:
    if val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return round(v, digits) if math.isfinite(v) else None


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


def _finite(val) -> float | None:
    if val is None or pd.isna(val):
        return None
    v = float(val)
    return v if math.isfinite(v) else None


def compute_features(df: pd.DataFrame, spy_close: pd.Series | None = None) -> pd.DataFrame:
    """종목별 엄격한 인과(causal) 지표 프레임 계산."""
    c = df["Close"].astype(float)
    h = df["High"].astype(float)
    l = df["Low"].astype(float)
    v = df["Volume"].astype(float)
    ret_1 = c.pct_change()
    ret_63 = c / c.shift(63) - 1
    ret_126 = c / c.shift(126) - 1
    ret_252 = c / c.shift(252) - 1
    vol_60 = ret_1.rolling(60, min_periods=20).std(ddof=1) * math.sqrt(252)
    vol_20 = ret_1.rolling(20, min_periods=10).std(ddof=1) * math.sqrt(252)
    dollar_vol_20 = (c * v).rolling(20, min_periods=5).mean()
    if spy_close is not None and not spy_close.empty:
        spy_aligned = spy_close.reindex(df.index, method="ffill")
        spy_ret_126 = spy_aligned / spy_aligned.shift(126) - 1
        rel_6m = ret_126 - spy_ret_126
    else:
        rel_6m = ret_126
    return pd.DataFrame({
        "close": c,
        "high": h,
        "low": l,
        "open": df["Open"].astype(float),
        "sma20": ta.sma(c, 20),
        "sma50": ta.sma(c, 50),
        "sma200": ta.sma(c, 200),
        "rsi14": ta.rsi(c, 14),
        "atr14": ta.atr(h, l, c, 14),
        "ret_63": ret_63,
        "ret_126": ret_126,
        "ret_252": ret_252,
        "vol_60": vol_60,
        "vol_20": vol_20,
        "dollar_vol_20": dollar_vol_20,
        "rel_6m": rel_6m,
    }, index=df.index)


def detect_regime(spy_row: dict[str, Any] | None) -> str:
    """SPY 일봉 특징 -> 'risk_on' | 'caution' | 'risk_off'."""
    if not spy_row:
        return "risk_on"
    c = _finite(spy_row.get("close"))
    s200 = _finite(spy_row.get("sma200"))
    vol = _finite(spy_row.get("vol_20"))
    if vol is None:
        vol = _finite(spy_row.get("vol_60"))
    if c is None or s200 is None:
        return "risk_on"
    if c <= s200:
        return "risk_off"
    if vol is not None and vol >= 0.28:
        return "caution"
    return "risk_on"


def _row_to_dict(row: pd.Series) -> dict[str, float | None]:
    return {k: _finite(v) for k, v in row.items()}


def score_candidates(
    preset_key: str,
    day_features: dict[str, dict[str, float | None]],
    sectors: dict[str, str],
    regime: str,
    fundamentals_map: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """당일(t일 종가) 기준 자동 선별 + 점수 순위 정렬."""
    fundamentals_map = fundamentals_map or {}
    out: list[dict[str, Any]] = []

    if preset_key == "defensive_rotation" and regime == "risk_off":
        for sym in DEFENSIVE_ETFS:
            feat = day_features.get(sym)
            if not feat:
                continue
            c, s50, atr = feat.get("close"), feat.get("sma50"), feat.get("atr14")
            r63, v60 = feat.get("ret_63") or 0.0, feat.get("vol_60") or 0.2
            if c is None or s50 is None or atr is None or atr <= 0 or c <= s50:
                continue
            score = round((r63 + 0.05) / max(v60, 0.08), 4)
            out.append({
                "symbol": sym,
                "sector": sectors.get(sym, DEFENSIVE_ETFS[sym]),
                "score": score,
                "price": _f(c, 4),
                "atr": _f(atr, 4),
                "detail": {"mode": "defensive", "ret_63": _f(r63, 4), "vol_60": _f(v60, 4), "vs_sma50": _f(c / s50 - 1, 4)},
            })
        out.sort(key=lambda x: x["score"], reverse=True)
        return out

    for sym, feat in day_features.items():
        if sym in BENCHMARKS or (sym in DEFENSIVE_ETFS and preset_key != "defensive_rotation"):
            continue
        if preset_key == "defensive_rotation" and sym in DEFENSIVE_ETFS:
            continue
        c = feat.get("close")
        s20, s50, s200 = feat.get("sma20"), feat.get("sma50"), feat.get("sma200")
        rsi, atr = feat.get("rsi14"), feat.get("atr14")
        r63, r126, r252 = feat.get("ret_63"), feat.get("ret_126"), feat.get("ret_252")
        vol60, dv20, rel6 = feat.get("vol_60"), feat.get("dollar_vol_20"), feat.get("rel_6m")
        if any(x is None for x in (c, s50, s200, rsi, atr)) or c < MIN_PRICE or atr <= 0:
            continue
        if dv20 is not None and dv20 < MIN_DOLLAR_VOL:
            continue
        fund = fundamentals_map.get(sym) or {}
        rev_g = _finite(fund.get("rev_growth_yoy"))
        eps_g = _finite(fund.get("eps_growth_yoy"))
        margin = _finite(fund.get("net_margin"))
        ni = _finite(fund.get("net_income"))

        if preset_key in ("momentum_leader", "ai_hybrid_leader"):
            if regime == "risk_off":
                continue
            rsi_lo, rsi_hi = (38, 78) if preset_key == "ai_hybrid_leader" else (40, 75)
            if not (c > s200 and s50 > s200 and (r63 or 0) > 0 and (r126 or 0) > 0 and rsi_lo <= rsi <= rsi_hi):
                continue
            v_pen = max(vol60 or 0.3, 0.12)
            base = 0.55 * (rel6 or 0) + 0.35 * (r63 or 0) - 0.25 * v_pen
            bonus = 0.0
            if rev_g is not None and rev_g > 10:
                bonus += 0.04
            if ni is not None and ni > 0:
                bonus += 0.02
            score = base + bonus
            detail = {"rel_6m": _f(rel6, 4), "ret_63": _f(r63, 4), "rsi14": _f(rsi, 1), "vol_60": _f(vol60, 4)}
            if rev_g is not None:
                detail["rev_g"] = _f(rev_g, 1)

        elif preset_key == "pullback_swing":
            if not (c > s200 and s50 > s200 and (r126 or 0) > 0):
                continue
            pullback = (rsi < 45) or (s20 is not None and c < s20)
            if not pullback:
                continue
            pull_depth = max(0.0, (50.0 - rsi) / 50.0)
            score = 0.5 * pull_depth + 0.35 * min(max(r126 or 0, 0), 1.0) - 0.2 * max(vol60 or 0.3, 0.12)
            detail = {"rsi14": _f(rsi, 1), "ret_126": _f(r126, 4), "vs_sma20": _f(c / s20 - 1, 4) if s20 else None, "vol_60": _f(vol60, 4)}

        elif preset_key == "quality_compounder":
            if not (c > s200 and (vol60 is None or vol60 < 0.45)):
                continue
            # 재무 데이터가 있으면 적자·역성장 제외, 없으면 저변동성 추세로 점수화(백테스트 호환)
            if fund:
                if (ni is not None and ni <= 0) or (rev_g is not None and rev_g < 0):
                    continue
            trend_adj = ((r126 or 0) * 0.6 + (r252 or r126 or 0) * 0.4) / max(vol60 or 0.25, 0.12)
            fund_bonus = 0.0
            if rev_g is not None:
                fund_bonus += min(max(rev_g / 100.0, -0.2), 0.5)
            if eps_g is not None:
                fund_bonus += min(max(eps_g / 100.0, -0.2), 0.5) * 0.8
            if margin is not None:
                fund_bonus += min(max(margin / 100.0, 0.0), 0.4) * 0.5
            score = trend_adj + fund_bonus
            detail = {"trend_adj": _f(trend_adj, 3), "vol_60": _f(vol60, 4), "rev_g": _f(rev_g, 1), "eps_g": _f(eps_g, 1), "margin": _f(margin, 1)}

        elif preset_key == "defensive_rotation":
            if not (c > s200 and (r63 or 0) > 0 and (r126 or 0) > 0):
                continue
            score = ((r63 or 0) + (r126 or 0)) / max(vol60 or 0.25, 0.10)
            detail = {"mode": "growth", "ret_63": _f(r63, 4), "ret_126": _f(r126, 4), "vol_60": _f(vol60, 4)}
        else:
            continue

        out.append({
            "symbol": sym,
            "sector": sectors.get(sym, "Other"),
            "score": round(float(score), 4),
            "price": _f(c, 4),
            "atr": _f(atr, 4),
            "detail": detail,
        })

    out.sort(key=lambda x: x["score"], reverse=True)
    return out


def initial_state(capital) -> dict[str, Any]:
    cap = _d(capital)
    return {
        "cash": str(cap),
        "positions": {},
        "pending_orders": [],
        "top_candidates": [],
        "peak_equity": str(cap),
        "spy_open": None,
        "qqq_open": None,
        "closes": {},
    }


def step_autopilot_day(
    preset_key: str,
    config: dict[str, Any],
    prior_state: dict[str, Any] | None,
    day: date,
    exec_bars: dict[str, dict[str, float]],
    day_features: dict[str, dict[str, float | None]],
    sectors: dict[str, str],
    regime: str,
    *,
    capital: float = 100000.0,
    spy_bar: dict[str, float] | None = None,
    qqq_bar: dict[str, float] | None = None,
    fundamentals_map: dict[str, dict[str, Any]] | None = None,
    ai_overlay: dict[str, Any] | None = None,
    can_trade: bool = True,
    allow_rebalance: bool = True,
    already_opened: bool = False,
    corp_done: bool = False,
    pre_entered: set[str] | None = None,
    pre_exited: set[str] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    """단일 거래일 완전 자동 정산 (순수 함수). (mark, orders, kill_reason) 반환."""
    fundamentals_map = fundamentals_map or {}
    st = initial_state(capital) if prior_state is None else prior_state
    cash = _d(st["cash"])
    peak_equity = _d(st.get("peak_equity", capital))
    positions: dict[str, dict[str, Any]] = {s: dict(p) for s, p in st.get("positions", {}).items()}
    pending_in: list[dict[str, Any]] = [dict(o) for o in st.get("pending_orders", [])]
    spy_open = _d(st["spy_open"]) if st.get("spy_open") is not None else None
    qqq_open = _d(st["qqq_open"]) if st.get("qqq_open") is not None else None
    prev_closes: dict[str, str] = dict(st.get("closes") or {})

    fee_rate = _d(config.get("fee_bps", 5.0)) / Decimal(10_000)
    slip_rate = _d(config.get("slip_bps", 5.0)) / Decimal(10_000)
    max_pos = int(config.get("max_positions", 5))
    max_per_sector = int(config.get("max_per_sector", 2))
    max_weight_pct = _d(config.get("max_weight_pct", 25.0))
    risk_pct = _d(config.get("risk_per_trade_pct", 1.5))
    sl_atr_mult = float(config.get("sl_atr_mult", 2.5))
    sl_hard_pct = float(config.get("sl_hard_pct", 8.0))
    tp_atr_mult = float(config.get("tp_atr_mult", 5.0))
    tp_hard_pct = float(config.get("tp_hard_pct", 25.0))
    trail_activate_pct = float(config.get("trail_activate_pct", 6.0))
    trail_atr_mult = float(config.get("trail_atr_mult", 2.2))
    time_stop_days = int(config.get("time_stop_days", 30))
    time_stop_min_ret = float(config.get("time_stop_min_ret", 2.0))
    max_dd = config.get("max_drawdown_pct")

    day_str = day.isoformat()
    orders: list[dict[str, Any]] = []

    def _close_pos(sym: str, raw_px: Decimal, signal_day: str, exit_kind: str, reason: str, open_px: Decimal):
        nonlocal cash
        pos = positions.pop(sym)
        q = int(pos["qty"])
        fill_px = raw_px * (Decimal(1) - slip_rate)
        gross = Decimal(q) * fill_px
        fee = gross * fee_rate
        proceeds = gross - fee
        cost_basis = _d(pos["cost_basis"])
        pnl = proceeds - cost_basis
        pnl_pct = float(pnl / cost_basis) if cost_basis > 0 else 0.0
        cash += proceeds
        orders.append({
            "signal_day": signal_day,
            "fill_day": day_str,
            "symbol": sym,
            "side": "sell",
            "exit_kind": exit_kind,
            "status": "filled",
            "qty": q,
            "open_px": _f(open_px, 4),
            "fill_px": _f(fill_px, 4),
            "fee": _f(fee, 4),
            "pnl": _f(pnl, 2),
            "pnl_pct": _f(pnl_pct, 6),
            "reason": reason,
            "score_detail": pos.get("score_detail"),
        })

    # Step A: 기업행사 (분할 -> 배당). 반드시 브래킷 체크 전에 분할 비율 반영!
    for s in list(positions):
        b = exec_bars.get(s)
        if not b:
            continue
        op = _d(b["open"])
        split_f = float(b.get("split") or 0.0)
        div_f = float(b.get("dividend") or 0.0)
        if split_f > 0 and not corp_done:
            ratio = _d(split_f)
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
                pos["entry_atr"] = str(_d(pos["entry_atr"]) / ratio)
                pos["high"] = str(_d(pos["high"]) / ratio)
                pos["stop_px"] = str(_d(pos["stop_px"]) / ratio)
                pos["target_px"] = str(_d(pos["target_px"]) / ratio)
                if pos.get("trailing_px") is not None:
                    pos["trailing_px"] = str(_d(pos["trailing_px"]) / ratio)
            else:
                del positions[s]
            orders.append({
                "signal_day": day_str, "fill_day": day_str, "symbol": s, "side": "split",
                "exit_kind": None, "status": "filled", "qty": new_qty - old_qty,
                "open_px": _f(op, 4), "fill_px": _f(op, 4), "fee": 0.0,
                "pnl": _f(cash_in_lieu, 2), "pnl_pct": None, "reason": f"액면분할 {split_f:g}:1", "score_detail": None,
            })
        if div_f > 0 and s in positions:
            q = int(positions[s]["qty"])
            amount = Decimal(q) * _d(div_f)
            cash += amount
            orders.append({
                "signal_day": day_str, "fill_day": day_str, "symbol": s, "side": "dividend",
                "exit_kind": None, "status": "filled", "qty": q,
                "open_px": _f(op, 4), "fill_px": _f(div_f, 4), "fee": 0.0,
                "pnl": _f(amount, 2), "pnl_pct": None, "reason": f"배당금 주당 ${div_f:.4f}", "score_detail": None,
            })

    # Step B: 전일 확정 시가 주문 (sell 먼저 -> buy) — 장중 이미 체결했으면 건너뛰고 상태만 이어받는다
    exited_today: set[str] = set(pre_exited or ())
    entered_today: set[str] = set(pre_entered or ())
    if can_trade and spy_open is None and spy_bar is not None and spy_bar["open"] > 0:
        spy_open = _d(spy_bar["open"])
    if can_trade and qqq_open is None and qqq_bar is not None and qqq_bar["open"] > 0:
        qqq_open = _d(qqq_bar["open"])
    if can_trade and not already_opened:
        for o in pending_in:
            if o["side"] != "sell":
                continue
            s = o["symbol"]
            if s not in positions or s not in exec_bars:
                continue
            op = _d(exec_bars[s]["open"])
            _close_pos(s, op, o["signal_day"], o.get("exit_kind") or "signal", o.get("reason", "신호 청산"), op)
            exited_today.add(s)

        # Buy orders in priority order (respecting max_positions, max_per_sector, ATR sizing)
        open_equity = cash + sum(
            Decimal(int(p["qty"])) * _d(exec_bars[s]["open"] if s in exec_bars else p.get("close", p["entry_px"]))
            for s, p in positions.items()
        )
        eff_max_pos = max_pos
        if preset_key in ("momentum_leader", "ai_hybrid_leader") and regime == "risk_off":
            eff_max_pos = 0
        elif preset_key in ("pullback_swing", "quality_compounder") and regime == "risk_off":
            eff_max_pos = max(1, max_pos // 2)

        sector_counts: dict[str, int] = {}
        for p in positions.values():
            sec = p.get("sector", "Other")
            sector_counts[sec] = sector_counts.get(sec, 0) + 1

        for o in pending_in:
            if o["side"] != "buy":
                continue
            s = o["symbol"]
            if s in positions or s in exited_today or s not in exec_bars:
                continue
            sec = o.get("sector") or sectors.get(s, "Other")
            if len(positions) >= eff_max_pos:
                continue
            if preset_key != "defensive_rotation" or regime != "risk_off":
                if sector_counts.get(sec, 0) >= max_per_sector:
                    continue
            op = _d(exec_bars[s]["open"])
            atr_val = float(o.get("atr") or 0.0)
            if atr_val <= 0:
                atr_val = float(op) * 0.025
            eff_sl_mult = sl_atr_mult * (0.8 if o.get("sl_tighten") else 1.0)
            eff_sl_hard = sl_hard_pct * (0.8 if o.get("sl_tighten") else 1.0)
            sl_dist = min(eff_sl_mult * atr_val, float(op) * eff_sl_hard / 100.0)
            sl_dist = max(sl_dist, float(op) * 0.015)
            tp_dist = min(tp_atr_mult * atr_val, float(op) * tp_hard_pct / 100.0)
            stop_px = max(Decimal("0.01"), op - _d(sl_dist))
            target_px = op + _d(tp_dist)

            fill_px = op * (Decimal(1) + slip_rate)
            unit = fill_px * (Decimal(1) + fee_rate)
            conv = o.get("conviction")
            conv_mult = _d(0.5 + 0.65 * max(0.0, min(1.0, float(conv)))) if conv is not None else Decimal(1)
            risk_budget = open_equity * risk_pct * conv_mult / Decimal(100)
            risk_shares = int(risk_budget // _d(sl_dist))
            max_wt_budget = min(cash, open_equity * max_weight_pct / Decimal(100))
            weight_shares = int(max_wt_budget // unit)
            qty = min(risk_shares, weight_shares)
            if qty < 1:
                orders.append({
                    "signal_day": o["signal_day"], "fill_day": day_str, "symbol": s, "side": "buy",
                    "exit_kind": None, "status": "skipped", "qty": 0,
                    "open_px": _f(op, 4), "fill_px": None, "fee": 0.0, "pnl": None, "pnl_pct": None,
                    "reason": "현금/비중 한도 부족", "score_detail": o.get("score_detail"),
                })
                continue
            gross = Decimal(qty) * fill_px
            fee = gross * fee_rate
            cost = gross + fee
            cash -= cost
            positions[s] = {
                "qty": qty,
                "cost_basis": str(cost),
                "avg_cost": str(cost / Decimal(qty)),
                "entry_px": str(op),
                "entry_atr": str(_d(atr_val)),
                "entry_day": day_str,
                "hold_days": 1,
                "high": str(op),
                "close": str(op),
                "market_value": str(Decimal(qty) * op),
                "stop_px": str(stop_px),
                "target_px": str(target_px),
                "trailing_px": None,
                "sector": sec,
                "entry_reason": o.get("reason", "자동 선정 진입"),
                "thesis": o.get("thesis") or o.get("reason", ""),
                "invalidation": o.get("invalidation") or "",
                "score_detail": o.get("score_detail"),
            }
            sector_counts[sec] = sector_counts.get(sec, 0) + 1
            entered_today.add(s)
            orders.append({
                "signal_day": o["signal_day"], "fill_day": day_str, "symbol": s, "side": "buy",
                "exit_kind": None, "status": "filled", "qty": qty,
                "open_px": _f(op, 4), "fill_px": _f(fill_px, 4), "fee": _f(fee, 4),
                "pnl": None, "pnl_pct": None,
                "reason": o.get("reason", "자동 선정 진입"), "score_detail": o.get("score_detail"),
            })

    # Step C: 장중 브래킷 주문(SL / TP / Trailing Stop) - 전일 기준가만 사용(미래 참조 없음)
    if can_trade:
        for s in list(positions):
            b = exec_bars.get(s)
            if not b:
                continue
            pos = positions[s]
            op, hi, lo = _d(b["open"]), _d(b["high"]), _d(b["low"])
            base_stop = _d(pos["stop_px"])
            trail_val = _d(pos["trailing_px"]) if pos.get("trailing_px") is not None else None
            if trail_val is not None and trail_val >= base_stop:
                eff_stop, eff_kind = trail_val, "trailing"
                stop_label = f"트레일링 스톱 도달 (${float(eff_stop):.2f})"
            else:
                eff_stop, eff_kind = base_stop, "sl"
                stop_label = f"손절가(SL) 도달 (${float(eff_stop):.2f})"
            target_px = _d(pos["target_px"])

            # 갭 이탈은 기존 보유 종목만 시가 체결
            if s not in entered_today and op <= eff_stop:
                _close_pos(s, op, day_str, eff_kind, f"시가 갭 {stop_label}", op)
                exited_today.add(s)
            elif s not in entered_today and op >= target_px:
                _close_pos(s, op, day_str, "tp", f"시가 갭 익절가(TP) 도달 (${float(target_px):.2f})", op)
                exited_today.add(s)
            # 같은 봉에서 둘 다 닿으면 보수적으로 손절/트레일링 우선
            elif lo <= eff_stop and hi >= target_px:
                _close_pos(s, eff_stop, day_str, eff_kind, f"동시 도달(보수적) {stop_label}", op)
                exited_today.add(s)
            elif lo <= eff_stop:
                _close_pos(s, eff_stop, day_str, eff_kind, stop_label, op)
                exited_today.add(s)
            elif hi >= target_px:
                _close_pos(s, target_px, day_str, "tp", f"익절가(TP) 도달 (${float(target_px):.2f})", op)
                exited_today.add(s)

    # Step D: 종가 평가, 다음 날용 트레일링 스톱 갱신, 킬스위치 점검
    invested = Decimal(0)
    closes_out = dict(prev_closes)
    for s, b in exec_bars.items():
        closes_out[s] = str(_d(b["close"]))

    for s, pos in positions.items():
        b = exec_bars.get(s)
        if b:
            cl = _d(b["close"])
            hi = _d(b["high"])
            if s not in entered_today:
                pos["hold_days"] = int(pos.get("hold_days", 0)) + 1
            pos["high"] = str(max(_d(pos["high"]), hi))
            pos["close"] = str(cl)
        else:
            cl = _d(pos["close"])
        mv = Decimal(int(pos["qty"])) * cl
        pos["market_value"] = str(mv)
        invested += mv

        entry_px_f = float(pos["entry_px"])
        high_f = float(pos["high"])
        entry_atr_f = float(pos["entry_atr"])
        if entry_px_f > 0 and (high_f / entry_px_f - 1.0) * 100.0 >= trail_activate_pct:
            mult = trail_atr_mult * (0.7 if regime == "risk_off" else 1.0)
            cand_trail = max(high_f - mult * entry_atr_f, entry_px_f)
            prev_trail = float(pos["trailing_px"]) if pos.get("trailing_px") is not None else 0.0
            pos["trailing_px"] = str(_d(round(max(prev_trail, cand_trail), 4)))

        ai_watch = ((ai_overlay or {}).get("position_watches") or {}).get(s)
        if ai_watch and ai_watch.get("action") == "tighten_stop":
            tight_px = max(float(pos["close"]) - 1.2 * entry_atr_f, float(pos["stop_px"]))
            prev_trail = float(pos["trailing_px"]) if pos.get("trailing_px") is not None else 0.0
            pos["trailing_px"] = str(_d(round(max(prev_trail, tight_px), 4)))

    equity = cash + invested
    peak_equity = max(peak_equity, equity)
    drawdown = float(equity / peak_equity - Decimal(1)) if peak_equity > 0 else 0.0

    spy_ret = round(float(_d(spy_bar["close"]) / spy_open - Decimal(1)), 6) if (spy_open and spy_bar and spy_bar["close"] > 0) else None
    qqq_ret = round(float(_d(qqq_bar["close"]) / qqq_open - Decimal(1)), 6) if (qqq_open and qqq_bar and qqq_bar["close"] > 0) else None

    kill_reason: str | None = None
    if max_dd is not None and drawdown <= -float(max_dd) / 100.0:
        kill_reason = f"포트폴리오 최대 낙폭 한도 초과 ({drawdown * 100:.2f}% <= -{float(max_dd):g}%)"

    # Step E: 장 마감 후 자동 종목 선별 및 다음 시가 예정 주문 생성
    candidates = score_candidates(preset_key, day_features, sectors, regime, fundamentals_map=fundamentals_map)
    pending_out: list[dict[str, Any]] = []
    if kill_reason is None:
        queued_sells: set[str] = set()
        for s, pos in list(positions.items()):
            feat = day_features.get(s)
            cl = float(pos["close"])
            entry_px_f = float(pos["entry_px"])
            ret_pct = (cl / entry_px_f - 1.0) * 100.0 if entry_px_f > 0 else 0.0
            hold_days = int(pos.get("hold_days", 0))
            fund = fundamentals_map.get(s) or {}

            sell_info: tuple[str, str] | None = None
            if preset_key == "defensive_rotation":
                is_def = s in DEFENSIVE_ETFS
                if regime == "risk_off" and not is_def:
                    sell_info = ("regime", "국면 전환(Risk-Off) 주식 청산")
                elif regime != "risk_off" and is_def:
                    sell_info = ("regime", "국면 전환(Risk-On) 방어 자산 청산")
                elif feat and feat.get("sma50") is not None and cl < feat["sma50"]:
                    sell_info = ("signal", "50일 이동평균 하향 이탈")
            elif preset_key == "quality_compounder":
                ni = _finite(fund.get("net_income"))
                rev_g = _finite(fund.get("rev_growth_yoy"))
                if (ni is not None and ni < 0) or (rev_g is not None and rev_g < -5.0):
                    sell_info = ("fundamental", "SEC 공시 실적 악화(적자/매출 급감)")
                elif feat and feat.get("sma200") is not None and cl < feat["sma200"]:
                    sell_info = ("signal", "200일 이동평균 하향 이탈")
            elif preset_key == "pullback_swing":
                if feat and feat.get("rsi14") is not None and feat["rsi14"] > 72:
                    sell_info = ("signal", f"RSI 과열 청산 ({feat['rsi14']:.1f})")
                elif feat and feat.get("sma50") is not None and cl < feat["sma50"]:
                    sell_info = ("signal", "50일 이동평균 하향 이탈")
            elif preset_key in ("momentum_leader", "ai_hybrid_leader"):
                if feat and feat.get("sma50") is not None and cl < feat["sma50"]:
                    sell_info = ("signal", "50일 이동평균 하향 이탈")

            ai_watch = ((ai_overlay or {}).get("position_watches") or {}).get(s)
            if sell_info is None and ai_watch and ai_watch.get("action") == "exit":
                sell_info = ("ai_risk", f"AI 리스크 청산: {ai_watch.get('reason', '')}"[:240])

            if sell_info is None and hold_days >= time_stop_days and ret_pct < time_stop_min_ret:
                sell_info = ("time_stop", f"타임스톱({hold_days}일 경과, 수익률 {ret_pct:+.1f}%)")

            if sell_info is not None:
                queued_sells.add(s)
                pending_out.append({
                    "symbol": s, "side": "sell", "signal_day": day_str,
                    "exit_kind": sell_info[0], "reason": sell_info[1],
                })

        if allow_rebalance:
            eff_max_pos = max_pos
            if preset_key in ("momentum_leader", "ai_hybrid_leader") and regime == "risk_off":
                eff_max_pos = 0
            elif preset_key in ("pullback_swing", "quality_compounder") and regime == "risk_off":
                eff_max_pos = max(1, max_pos // 2)

            projected_held = {s for s in positions if s not in queued_sells}
            sector_counts: dict[str, int] = {}
            for s in projected_held:
                sec = positions[s].get("sector", "Other")
                sector_counts[sec] = sector_counts.get(sec, 0) + 1

            buy_pool = candidates
            entry_reviews = (ai_overlay or {}).get("entry_reviews") or {}
            committee_sel = (ai_overlay or {}).get("committee_selected")
            if ai_overlay is not None:
                by_sym = {c["symbol"]: c for c in candidates}
                if committee_sel is not None:
                    buy_pool = [
                        by_sym[sym] for sym in committee_sel
                        if sym in by_sym and (entry_reviews.get(sym) or {}).get("decision") != "veto"
                    ]
                else:
                    buy_pool = [c for c in candidates if (entry_reviews.get(c["symbol"]) or {}).get("decision") != "veto"]

            slots = max(0, eff_max_pos - len(projected_held))
            for cand in buy_pool:
                if slots <= 0:
                    break
                sym = cand["symbol"]
                if sym in projected_held or sym in queued_sells or sym in exited_today:
                    continue
                sec = cand["sector"]
                if not (preset_key == "defensive_rotation" and regime == "risk_off"):
                    if sector_counts.get(sec, 0) >= max_per_sector:
                        continue
                rev = entry_reviews.get(sym) or {}
                reason = f"자동 선별 점수 {cand['score']:.3f} ({sec})"
                if rev:
                    tag = "승인" if rev.get("decision") == "approve" else "주의"
                    reason = f"AI {tag} (확신 {float(rev.get('conviction') or 0):.2f}) · {rev.get('catalyst') or rev.get('thesis') or reason}"[:240]
                order_obj: dict[str, Any] = {
                    "symbol": sym,
                    "side": "buy",
                    "signal_day": day_str,
                    "sector": sec,
                    "atr": cand["atr"],
                    "score": cand["score"],
                    "score_detail": cand["detail"],
                    "reason": reason,
                }
                if rev:
                    order_obj["conviction"] = rev.get("conviction")
                    order_obj["sl_tighten"] = bool(rev.get("sl_tighten"))
                    order_obj["thesis"] = rev.get("thesis") or ""
                    order_obj["invalidation"] = rev.get("invalidation") or ""
                pending_out.append(order_obj)
                sector_counts[sec] = sector_counts.get(sec, 0) + 1
                slots -= 1

    new_state = {
        "phase": "eod",
        "cash": str(cash),
        "positions": positions,
        "pending_orders": pending_out,
        "top_candidates": candidates[:10],
        "peak_equity": str(peak_equity),
        "spy_open": str(spy_open) if spy_open is not None else None,
        "qqq_open": str(qqq_open) if qqq_open is not None else None,
        "closes": closes_out,
    }
    mark = {
        "day": day,
        "equity": equity,
        "cash": cash,
        "spy_return": spy_ret,
        "qqq_return": qqq_ret,
        "drawdown": round(drawdown, 6),
        "regime": regime,
        "state": new_state,
    }
    return mark, orders, kill_reason


def step_autopilot_intraday(
    preset_key: str,
    config: dict[str, Any],
    prior_state: dict[str, Any] | None,
    day: date,
    intraday_bars: dict[str, dict[str, float]],
    sectors: dict[str, str],
    regime: str,
    *,
    capital: float = 100000.0,
    spy_bar: dict[str, float] | None = None,
    qqq_bar: dict[str, float] | None = None,
    open_gate_reviews: dict[str, dict[str, Any]] | None = None,
    ai_watches: dict[str, dict[str, Any]] | None = None,
    can_trade: bool = True,
    now_iso: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    """장중 5분 실시간 시가 체결·브래킷 청산·AI 개장/감시 즉시 반영 (순수 함수)."""
    st = initial_state(capital) if prior_state is None else dict(prior_state)
    day_str = day.isoformat()
    same_intraday = st.get("phase") == "intraday" and st.get("intraday_day") == day_str

    cash = _d(st["cash"])
    peak_equity = _d(st.get("peak_equity", capital))
    positions: dict[str, dict[str, Any]] = {s: dict(p) for s, p in st.get("positions", {}).items()}
    pending_in: list[dict[str, Any]] = [dict(o) for o in st.get("pending_orders", [])]
    spy_open = _d(st["spy_open"]) if st.get("spy_open") is not None else None
    qqq_open = _d(st["qqq_open"]) if st.get("qqq_open") is not None else None
    prev_closes: dict[str, str] = dict(st.get("closes") or {})
    top_candidates = list(st.get("top_candidates") or [])

    open_executed = bool(st.get("open_executed")) if same_intraday else False
    corp_split_done = bool(st.get("corp_split_done")) if same_intraday else False
    entered_today: set[str] = set(st.get("entered_today") or []) if same_intraday else set()
    exited_today: set[str] = set(st.get("exited_today") or []) if same_intraday else set()
    checkpoints_done: list[str] = list(st.get("intraday_checkpoints_done") or []) if same_intraday else []
    ai_alert_ts: dict[str, str] = dict(st.get("ai_alert_ts") or {}) if same_intraday else {}

    fee_rate = _d(config.get("fee_bps", 5.0)) / Decimal(10_000)
    slip_rate = _d(config.get("slip_bps", 5.0)) / Decimal(10_000)
    max_pos = int(config.get("max_positions", 5))
    max_per_sector = int(config.get("max_per_sector", 2))
    max_weight_pct = _d(config.get("max_weight_pct", 25.0))
    risk_pct = _d(config.get("risk_per_trade_pct", 1.5))
    sl_atr_mult = float(config.get("sl_atr_mult", 2.5))
    sl_hard_pct = float(config.get("sl_hard_pct", 8.0))
    tp_atr_mult = float(config.get("tp_atr_mult", 5.0))
    tp_hard_pct = float(config.get("tp_hard_pct", 25.0))
    max_dd = config.get("max_drawdown_pct")

    open_gate_reviews = open_gate_reviews or {}
    ai_watches = ai_watches or {}
    orders: list[dict[str, Any]] = []
    pending_out: list[dict[str, Any]] = list(pending_in)

    def _close_pos(sym: str, raw_px: Decimal, signal_day: str, exit_kind: str, reason: str, open_px: Decimal):
        nonlocal cash
        pos = positions.pop(sym)
        q = int(pos["qty"])
        fill_px = raw_px * (Decimal(1) - slip_rate)
        gross = Decimal(q) * fill_px
        fee = gross * fee_rate
        proceeds = gross - fee
        cost_basis = _d(pos["cost_basis"])
        pnl = proceeds - cost_basis
        pnl_pct = float(pnl / cost_basis) if cost_basis > 0 else 0.0
        cash += proceeds
        orders.append({
            "signal_day": signal_day,
            "fill_day": day_str,
            "symbol": sym,
            "side": "sell",
            "exit_kind": exit_kind,
            "status": "filled",
            "qty": q,
            "open_px": _f(open_px, 4),
            "fill_px": _f(fill_px, 4),
            "fee": _f(fee, 4),
            "pnl": _f(pnl, 2),
            "pnl_pct": _f(pnl_pct, 6),
            "reason": reason,
            "score_detail": pos.get("score_detail"),
        })

    if can_trade and spy_open is None and spy_bar is not None and spy_bar["open"] > 0:
        spy_open = _d(spy_bar["open"])
    if can_trade and qqq_open is None and qqq_bar is not None and qqq_bar["open"] > 0:
        qqq_open = _d(qqq_bar["open"])

    # Step I-1: 개장 1회 시가 체결 (sell -> buy, AI Open Gate 반영)
    if can_trade and not open_executed:
        pending_ready = any(o["symbol"] in intraday_bars for o in pending_in)
        if not pending_in and spy_bar is not None:
            open_executed = True
            pending_out = []
        elif pending_in and (pending_ready or spy_bar is not None):
            for o in pending_in:
                if o["side"] != "sell":
                    continue
                s = o["symbol"]
                if s not in positions or s not in intraday_bars:
                    continue
                op = _d(intraday_bars[s]["open"])
                _close_pos(s, op, o["signal_day"], o.get("exit_kind") or "signal", o.get("reason", "신호 청산"), op)
                exited_today.add(s)

            open_equity = cash + sum(
                Decimal(int(p["qty"])) * _d(intraday_bars[s]["open"] if s in intraday_bars else p.get("close", p["entry_px"]))
                for s, p in positions.items()
            )
            eff_max_pos = max_pos
            if preset_key in ("momentum_leader", "ai_hybrid_leader") and regime == "risk_off":
                eff_max_pos = 0
            elif preset_key in ("pullback_swing", "quality_compounder") and regime == "risk_off":
                eff_max_pos = max(1, max_pos // 2)

            sector_counts: dict[str, int] = {}
            for p in positions.values():
                sec = p.get("sector", "Other")
                sector_counts[sec] = sector_counts.get(sec, 0) + 1

            for o in pending_in:
                if o["side"] != "buy":
                    continue
                s = o["symbol"]
                if s in positions or s in exited_today or s not in intraday_bars:
                    continue
                op = _d(intraday_bars[s]["open"])
                gate = open_gate_reviews.get(s)
                if gate and gate.get("action") == "cancel":
                    orders.append({
                        "signal_day": o["signal_day"], "fill_day": day_str, "symbol": s, "side": "buy",
                        "exit_kind": None, "status": "skipped", "qty": 0,
                        "open_px": _f(op, 4), "fill_px": None, "fee": 0.0, "pnl": None, "pnl_pct": None,
                        "reason": f"AI 개장 보류: {gate.get('reason', '')}"[:240],
                        "score_detail": o.get("score_detail"),
                    })
                    continue

                sec = o.get("sector") or sectors.get(s, "Other")
                if len(positions) >= eff_max_pos:
                    continue
                if preset_key != "defensive_rotation" or regime != "risk_off":
                    if sector_counts.get(sec, 0) >= max_per_sector:
                        continue

                atr_val = float(o.get("atr") or 0.0)
                if atr_val <= 0:
                    atr_val = float(op) * 0.025
                sl_tight = bool(o.get("sl_tighten")) or bool(gate and (gate.get("sl_tighten") or gate.get("action") == "caution"))
                eff_sl_mult = sl_atr_mult * (0.8 if sl_tight else 1.0)
                eff_sl_hard = sl_hard_pct * (0.8 if sl_tight else 1.0)
                sl_dist = min(eff_sl_mult * atr_val, float(op) * eff_sl_hard / 100.0)
                sl_dist = max(sl_dist, float(op) * 0.015)
                tp_dist = min(tp_atr_mult * atr_val, float(op) * tp_hard_pct / 100.0)
                stop_px = max(Decimal("0.01"), op - _d(sl_dist))
                target_px = op + _d(tp_dist)

                fill_px = op * (Decimal(1) + slip_rate)
                unit = fill_px * (Decimal(1) + fee_rate)
                conv = o.get("conviction")
                conv_mult = _d(0.5 + 0.65 * max(0.0, min(1.0, float(conv)))) if conv is not None else Decimal(1)
                risk_budget = open_equity * risk_pct * conv_mult / Decimal(100)
                risk_shares = int(risk_budget // _d(sl_dist))
                max_wt_budget = min(cash, open_equity * max_weight_pct / Decimal(100))
                weight_shares = int(max_wt_budget // unit)
                qty = min(risk_shares, weight_shares)
                if qty < 1:
                    orders.append({
                        "signal_day": o["signal_day"], "fill_day": day_str, "symbol": s, "side": "buy",
                        "exit_kind": None, "status": "skipped", "qty": 0,
                        "open_px": _f(op, 4), "fill_px": None, "fee": 0.0, "pnl": None, "pnl_pct": None,
                        "reason": "현금/비중 한도 부족", "score_detail": o.get("score_detail"),
                    })
                    continue

                gross = Decimal(qty) * fill_px
                fee = gross * fee_rate
                cost = gross + fee
                cash -= cost
                reason = o.get("reason", "자동 선정 진입")
                if gate and gate.get("action") == "caution":
                    reason = f"{reason} (개장 주의·손절 강화)"[:240]
                positions[s] = {
                    "qty": qty,
                    "cost_basis": str(cost),
                    "avg_cost": str(cost / Decimal(qty)),
                    "entry_px": str(op),
                    "entry_atr": str(_d(atr_val)),
                    "entry_day": day_str,
                    "hold_days": 1,
                    "high": str(op),
                    "close": str(op),
                    "market_value": str(Decimal(qty) * op),
                    "stop_px": str(stop_px),
                    "target_px": str(target_px),
                    "trailing_px": None,
                    "sector": sec,
                    "entry_reason": reason,
                    "thesis": o.get("thesis") or reason,
                    "invalidation": o.get("invalidation") or "",
                    "score_detail": o.get("score_detail"),
                }
                sector_counts[sec] = sector_counts.get(sec, 0) + 1
                entered_today.add(s)
                orders.append({
                    "signal_day": o["signal_day"], "fill_day": day_str, "symbol": s, "side": "buy",
                    "exit_kind": None, "status": "filled", "qty": qty,
                    "open_px": _f(op, 4), "fill_px": _f(fill_px, 4), "fee": _f(fee, 4),
                    "pnl": None, "pnl_pct": None,
                    "reason": reason, "score_detail": o.get("score_detail"),
                })
            open_executed = True
            pending_out = []

    # Step I-2: 장중 브래킷 실시간 감시 (SL / TP / Trailing Stop)
    if can_trade:
        for s in list(positions):
            b = intraday_bars.get(s)
            if not b:
                continue
            pos = positions[s]
            op, hi, lo = _d(b["open"]), _d(b["high"]), _d(b["low"])
            base_stop = _d(pos["stop_px"])
            trail_val = _d(pos["trailing_px"]) if pos.get("trailing_px") is not None else None
            if trail_val is not None and trail_val >= base_stop:
                eff_stop, eff_kind = trail_val, "trailing"
                stop_label = f"트레일링 스톱 도달 (${float(eff_stop):.2f})"
            else:
                eff_stop, eff_kind = base_stop, "sl"
                stop_label = f"손절가(SL) 도달 (${float(eff_stop):.2f})"
            target_px = _d(pos["target_px"])

            if s not in entered_today and op <= eff_stop:
                _close_pos(s, op, day_str, eff_kind, f"시가 갭 {stop_label}", op)
                exited_today.add(s)
            elif s not in entered_today and op >= target_px:
                _close_pos(s, op, day_str, "tp", f"시가 갭 익절가(TP) 도달 (${float(target_px):.2f})", op)
                exited_today.add(s)
            elif lo <= eff_stop and hi >= target_px:
                _close_pos(s, eff_stop, day_str, eff_kind, f"동시 도달(보수적) {stop_label}", op)
                exited_today.add(s)
            elif lo <= eff_stop:
                _close_pos(s, eff_stop, day_str, eff_kind, stop_label, op)
                exited_today.add(s)
            elif hi >= target_px:
                _close_pos(s, target_px, day_str, "tp", f"익절가(TP) 도달 (${float(target_px):.2f})", op)
                exited_today.add(s)

    # Step I-3: 장중 AI 보유 감시 즉시 반영 (exit -> 현재가 청산, tighten_stop -> 추적 손절 즉시 상향)
    if can_trade and ai_watches:
        for s in list(positions):
            watch = ai_watches.get(s)
            b = intraday_bars.get(s)
            if not watch or not b:
                continue
            action = watch.get("action")
            cl = _d(b["close"])
            op = _d(b["open"])
            if action == "exit":
                _close_pos(s, cl, day_str, "ai_risk", f"AI 장중 리스크 청산: {watch.get('reason', '')}"[:240], op)
                exited_today.add(s)
            elif action == "tighten_stop":
                pos = positions[s]
                entry_atr_f = float(pos["entry_atr"])
                tight_px = max(float(cl) - 1.2 * entry_atr_f, float(pos["stop_px"]))
                prev_trail = float(pos["trailing_px"]) if pos.get("trailing_px") is not None else 0.0
                pos["trailing_px"] = str(_d(round(max(prev_trail, tight_px), 4)))

    # Step I-4: 실시간 평가 & 킬스위치 점검 (hold_days는 EOD에서만 증가)
    invested = Decimal(0)
    for s, pos in positions.items():
        b = intraday_bars.get(s)
        if b:
            cl = _d(b["close"])
            hi = _d(b["high"])
            pos["high"] = str(max(_d(pos["high"]), hi))
            pos["close"] = str(cl)
        else:
            cl = _d(pos["close"])
        mv = Decimal(int(pos["qty"])) * cl
        pos["market_value"] = str(mv)
        invested += mv

    equity = cash + invested
    peak_equity = max(peak_equity, equity)
    drawdown = float(equity / peak_equity - Decimal(1)) if peak_equity > 0 else 0.0
    spy_ret = round(float(_d(spy_bar["close"]) / spy_open - Decimal(1)), 6) if (spy_open and spy_bar and spy_bar["close"] > 0) else None
    qqq_ret = round(float(_d(qqq_bar["close"]) / qqq_open - Decimal(1)), 6) if (qqq_open and qqq_bar and qqq_bar["close"] > 0) else None

    kill_reason: str | None = None
    if max_dd is not None and drawdown <= -float(max_dd) / 100.0:
        kill_reason = f"포트폴리오 최대 낙폭 한도 초과 ({drawdown * 100:.2f}% <= -{float(max_dd):g}%)"
        pending_out = []

    new_state = {
        "phase": "intraday",
        "intraday_day": day_str,
        "intraday_updated_at": now_iso or datetime.now(timezone.utc).isoformat(),
        "open_executed": open_executed,
        "corp_split_done": corp_split_done,
        "entered_today": sorted(entered_today),
        "exited_today": sorted(exited_today),
        "intraday_checkpoints_done": checkpoints_done,
        "ai_alert_ts": ai_alert_ts,
        "cash": str(cash),
        "positions": positions,
        "pending_orders": pending_out,
        "top_candidates": top_candidates,
        "peak_equity": str(peak_equity),
        "spy_open": str(spy_open) if spy_open is not None else None,
        "qqq_open": str(qqq_open) if qqq_open is not None else None,
        "closes": prev_closes,
    }
    mark = {
        "day": day,
        "equity": equity,
        "cash": cash,
        "spy_return": spy_ret,
        "qqq_return": qqq_ret,
        "drawdown": round(drawdown, 6),
        "regime": regime,
        "state": new_state,
    }
    return mark, orders, kill_reason


def _days_between(start_iso: str | None, end_iso: str | None) -> int:
    if not start_iso or not end_iso:
        return 0
    try:
        return max(0, (date.fromisoformat(end_iso) - date.fromisoformat(start_iso)).days)
    except ValueError:
        return 0


def _pair_round_trips(
    orders: list[dict[str, Any]],
    open_positions: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """시간순 체결 주문에서 종목별 FIFO로 매수↔매도 왕복 거래를 묶고 미청산 포지션을 붙인다."""
    queues: dict[str, list[dict[str, Any]]] = {}
    trips: list[dict[str, Any]] = []

    for o in orders:
        side = o.get("side")
        if o.get("status") != "filled" or side not in ("buy", "sell"):
            continue
        sym = o["symbol"]
        if side == "buy":
            queues.setdefault(sym, []).append(o)
            continue

        q_list = queues.get(sym)
        buy = q_list.pop(0) if q_list else None
        entry_day = str(buy["fill_day"]) if buy else None
        exit_day = str(o["fill_day"]) if o.get("fill_day") else None
        entry_px = (buy.get("fill_px") if buy.get("fill_px") is not None else buy.get("open_px")) if buy else None
        exit_px = o.get("fill_px") if o.get("fill_px") is not None else o.get("open_px")
        buy_fee = float(buy.get("fee") or 0.0) if buy else 0.0
        sell_fee = float(o.get("fee") or 0.0)
        trips.append({
            "symbol": sym,
            "open": False,
            "entry_day": entry_day,
            "exit_day": exit_day,
            "qty": int(o.get("qty") or 0),
            "entry_px": _f(entry_px, 4),
            "exit_px": _f(exit_px, 4),
            "fee": _f(buy_fee + sell_fee, 4),
            "pnl": _f(o.get("pnl"), 2),
            "pnl_pct": _f(o.get("pnl_pct"), 6),
            "hold_days": _days_between(entry_day, exit_day),
            "exit_kind": o.get("exit_kind") or "signal",
            "entry_reason": str(buy.get("reason") or "") if buy else "",
            "exit_reason": str(o.get("reason") or ""),
            "stop_px": None,
            "target_px": None,
            "trailing_px": None,
        })

    for sym, pos in sorted((open_positions or {}).items()):
        q_list = queues.get(sym)
        buy = q_list[-1] if q_list else None
        entry_day = str(pos.get("entry_day") or (buy.get("fill_day") if buy else "") or "") or None
        cost_basis = _finite(pos.get("cost_basis"))
        mv = _finite(pos.get("market_value"))
        unrealized = (mv - cost_basis) if (mv is not None and cost_basis is not None) else None
        unrealized_pct = (unrealized / cost_basis) if (unrealized is not None and cost_basis and cost_basis > 0) else None
        trips.append({
            "symbol": sym,
            "open": True,
            "entry_day": entry_day,
            "exit_day": None,
            "qty": int(pos.get("qty") or 0),
            "entry_px": _f(buy.get("fill_px") if buy and buy.get("fill_px") is not None
                           else pos.get("avg_cost") or pos.get("entry_px"), 4),
            "exit_px": _f(pos.get("close"), 4),
            "fee": _f(buy.get("fee") if buy else 0.0, 4),
            "pnl": _f(unrealized, 2),
            "pnl_pct": _f(unrealized_pct, 6),
            "hold_days": int(pos.get("hold_days") or 1),
            "exit_kind": None,
            "entry_reason": str(pos.get("entry_reason") or (buy.get("reason") if buy else "") or ""),
            "exit_reason": "보유 중",
            "stop_px": _f(pos.get("stop_px"), 4),
            "target_px": _f(pos.get("target_px"), 4),
            "trailing_px": _f(pos.get("trailing_px"), 4) if pos.get("trailing_px") is not None else None,
        })

    trips.sort(key=lambda t: (1 if t["open"] else 0, t["exit_day"] or "", t["entry_day"] or ""), reverse=True)
    return trips


def _exit_breakdown(orders: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[float]] = {}
    for o in orders:
        if o.get("side") == "sell" and o.get("status") == "filled":
            k = o.get("exit_kind") or "signal"
            groups.setdefault(k, []).append(float(o["pnl_pct"]) if o.get("pnl_pct") is not None else 0.0)
    return {
        k: {"n": len(vs), "avg_ret": _f(sum(vs) / len(vs), 4), "win_rate": _f(sum(1 for v in vs if v > 0) / len(vs), 4)}
        for k, vs in sorted(groups.items())
    }


def simulate_bot(
    preset_key: str,
    config: dict[str, Any],
    feature_frames: dict[str, pd.DataFrame],
    sectors: dict[str, str],
    spy_df: pd.DataFrame,
    qqq_df: pd.DataFrame | None = None,
    *,
    capital: float = 100000.0,
    days_limit: int = BACKTEST_DAYS,
    fundamentals_by_sym: dict[str, pd.DataFrame] | None = None,
) -> tuple[dict[str, Any], list[list[float]]]:
    """동일 엔진으로 과거 다종목 자동 선별 백테스트 실행. (summary, curve) 반환."""
    if spy_df is None or spy_df.empty or not feature_frames:
        raise ValueError("백테스트할 시세 데이터가 부족합니다.")
    spy_feat = compute_features(spy_df)
    common_days = spy_df.index[-days_limit:]
    if len(common_days) < 20:
        raise ValueError("백테스트 기간이 너무 짧습니다.")

    # Pre-index feature records per symbol for fast lookup
    sym_maps: dict[str, dict[pd.Timestamp, dict[str, float | None]]] = {}
    for sym, ff in feature_frames.items():
        if sym in BENCHMARKS or ff.empty:
            continue
        sub = ff.reindex(common_days)
        sym_maps[sym] = {d: _row_to_dict(sub.loc[d]) for d in common_days if pd.notna(sub.at[d, "close"])}
    spy_map = {d: _row_to_dict(spy_feat.loc[d]) for d in common_days if d in spy_feat.index}
    qqq_sub = qqq_df.reindex(common_days) if qqq_df is not None and not qqq_df.empty else None
    reb_days = max(1, int(config.get("rebalance_days", 1)))

    state = None
    all_orders: list[dict[str, Any]] = []
    equities: list[float] = []
    spy_rets: list[float] = []
    dates_used: list[pd.Timestamp] = []

    for i, d in enumerate(common_days):
        exec_bars: dict[str, dict[str, float]] = {}
        day_feats: dict[str, dict[str, float | None]] = {}
        for sym, mp in sym_maps.items():
            row = mp.get(d)
            if not row or row["open"] is None or row["close"] is None or row["open"] <= 0 or row["close"] <= 0:
                continue
            day_feats[sym] = row
            exec_bars[sym] = {
                "open": row["open"], "high": row["high"] or row["close"],
                "low": row["low"] or row["close"], "close": row["close"],
                "dividend": 0.0, "split": 0.0,
            }
        if not exec_bars:
            continue
        spy_row = spy_map.get(d)
        spy_bar = None
        if spy_row and spy_row["open"] and spy_row["close"]:
            spy_bar = {"open": spy_row["open"], "high": spy_row["high"] or spy_row["close"],
                       "low": spy_row["low"] or spy_row["close"], "close": spy_row["close"]}
        qqq_bar = None
        if qqq_sub is not None and pd.notna(qqq_sub.at[d, "Close"]):
            qqq_bar = {"open": float(qqq_sub.at[d, "Open"]), "close": float(qqq_sub.at[d, "Close"])}
        fmap: dict[str, dict[str, Any]] = {}
        if fundamentals_by_sym:
            for sym, fdf in fundamentals_by_sym.items():
                if d in fdf.index:
                    r = fdf.loc[d]
                    fmap[sym] = {k: _finite(r.get(k)) for k in ("rev_growth_yoy", "eps_growth_yoy", "net_margin", "net_income")}
        regime = detect_regime(spy_row)
        mark, day_orders, _ = step_autopilot_day(
            preset_key, config, state, d.date(), exec_bars, day_feats, sectors, regime,
            capital=capital, spy_bar=spy_bar, qqq_bar=qqq_bar, fundamentals_map=fmap,
            can_trade=(i > 0), allow_rebalance=(i % reb_days == 0),
        )
        state = mark["state"]
        all_orders.extend(day_orders)
        equities.append(float(mark["equity"]))
        spy_rets.append(mark["spy_return"] if mark["spy_return"] is not None else 0.0)
        dates_used.append(d)

    if len(equities) < 2:
        raise ValueError("백테스트 결과가 부족합니다.")

    eq_arr = np.array([capital, *equities], dtype=float)
    ret = float(eq_arr[-1] / capital - 1.0)
    n_days = len(equities)
    cagr = (eq_arr[-1] / capital) ** (252 / max(n_days, 1)) - 1.0 if eq_arr[-1] > 0 else -1.0
    daily_rets = np.diff(eq_arr) / eq_arr[:-1]
    sd = float(np.std(daily_rets, ddof=1)) if len(daily_rets) >= 20 else 0.0
    sharpe = float(np.mean(daily_rets) / sd * math.sqrt(252)) if sd > 0 else 0.0
    mdd = float((eq_arr / np.maximum.accumulate(eq_arr) - 1.0).min())

    spy_ret = spy_rets[-1]
    spy_cagr = (1.0 + spy_ret) ** (252 / max(n_days, 1)) - 1.0 if (1.0 + spy_ret) > 0 else -1.0
    oos_len = min(252, n_days - 1)
    if oos_len >= 20:
        oos_ret = float(equities[-1] / equities[-1 - oos_len] - 1.0)
        base_spy = 1.0 + spy_rets[-1 - oos_len]
        oos_spy_ret = float((1.0 + spy_rets[-1]) / base_spy - 1.0) if base_spy > 0 else 0.0
        oos_excess = oos_ret - oos_spy_ret
    else:
        oos_ret = oos_spy_ret = oos_excess = None

    closed = [o for o in all_orders if o["side"] == "sell" and o["status"] == "filled"]
    wins = [float(o["pnl"]) for o in closed if (o["pnl"] or 0) > 0]
    losses = [float(o["pnl"]) for o in closed if (o["pnl"] or 0) <= 0]
    win_pcts = [float(o["pnl_pct"]) for o in closed if (o["pnl_pct"] or 0) > 0]
    loss_pcts = [float(o["pnl_pct"]) for o in closed if (o["pnl_pct"] or 0) <= 0]
    win_rate = len(wins) / len(closed) if closed else None
    pf = (min(sum(wins) / -sum(losses), 99.0) if losses else (99.0 if wins else None)) if closed else None
    total_costs = sum(float(o["fee"] or 0.0) for o in all_orders if o["status"] == "filled")

    step = max(1, n_days // 180)
    idx = list(range(0, n_days, step))
    if idx[-1] != n_days - 1:
        idx.append(n_days - 1)
    curve = [
        [int(dates_used[k].timestamp()), round(equities[k] / capital, 5), round(1.0 + spy_rets[k], 5)]
        for k in idx
    ]

    filled_orders = [o for o in all_orders if o.get("side") in ("buy", "sell") and o.get("status") == "filled"]
    recent_orders = [
        {
            "signal_day": o["signal_day"],
            "fill_day": o["fill_day"],
            "symbol": o["symbol"],
            "side": o["side"],
            "exit_kind": o.get("exit_kind"),
            "status": o["status"],
            "qty": int(o["qty"]),
            "open_px": o.get("open_px"),
            "fill_px": o.get("fill_px"),
            "fee": o.get("fee"),
            "pnl": o.get("pnl"),
            "pnl_pct": o.get("pnl_pct"),
            "reason": o.get("reason", ""),
        }
        for o in reversed(filled_orders[-120:])
    ]
    recent_trades = _pair_round_trips(all_orders, state.get("positions") if state else None)[:120]

    summary = {
        "start": str(dates_used[0].date()),
        "end": str(dates_used[-1].date()),
        "trading_days": n_days,
        "universe_size": len(sym_maps),
        "ret": _f(ret, 4),
        "cagr": _f(cagr, 4),
        "sharpe": _f(sharpe, 3),
        "drawdown": _f(mdd, 4),
        "trades": len(filled_orders),
        "closed_trades": len(closed),
        "win_rate": _f(win_rate, 4),
        "profit_factor": _f(pf, 3),
        "avg_win_pct": _f(sum(win_pcts) / len(win_pcts), 4) if win_pcts else None,
        "avg_loss_pct": _f(sum(loss_pcts) / len(loss_pcts), 4) if loss_pcts else None,
        "costs": _f(total_costs, 2),
        "spy_ret": _f(spy_ret, 4),
        "spy_cagr": _f(spy_cagr, 4),
        "excess_ret": _f(ret - spy_ret, 4),
        "oos_ret": _f(oos_ret, 4),
        "oos_spy_ret": _f(oos_spy_ret, 4),
        "oos_excess": _f(oos_excess, 4),
        "exit_breakdown": _exit_breakdown(all_orders),
        "recent_orders": recent_orders,
        "recent_trades": recent_trades,
    }
    return summary, curve


def _bot_row(row) -> dict[str, Any]:
    return {
        "id": row[0], "key": row[1], "name": row[2], "description": row[3],
        "capital": float(row[4]), "config": dict(row[5]), "status": row[6],
        "halt_reason": row[7], "warning": row[8], "backtest_summary": row[9],
        "backtest_curve": row[10], "backtest_updated_at": row[11],
        "started": row[12], "updated_at": row[13],
    }


_BOT_COLS = (
    "id, key, name, description, capital, config, status, halt_reason, warning, "
    "backtest_summary, backtest_curve, backtest_updated_at, started, updated_at"
)


def bootstrap_bots(db) -> int:
    """기본 자동매매 봇(신규 프리셋 포함)을 프리셋당 최초 1회 자동 생성한다."""
    with db.pool.connection() as c, c.transaction():
        row = c.execute("SELECT value FROM stock.autopilot_meta WHERE key='bootstrapped_keys'").fetchone()
        done_keys = set(row[0]) if (row and isinstance(row[0], list)) else set()
        # 기존 bootstrapped 플래그만 있는 DB 호환
        if not done_keys and c.execute("SELECT 1 FROM stock.autopilot_meta WHERE key='bootstrapped'").fetchone():
            existing = {r[0] for r in c.execute("SELECT key FROM stock.autopilot_bot").fetchall()}
            done_keys = existing
        created = 0
        for key, p in PRESETS.items():
            if key in done_keys:
                continue
            res = c.execute(
                """INSERT INTO stock.autopilot_bot(key, name, description, capital, config, status)
                VALUES (%s,%s,%s,%s,%s,'active') ON CONFLICT (key) DO NOTHING RETURNING id""",
                (key, p["name"], p["description"], p["capital"], Jsonb(p["config"])),
            ).fetchone()
            if res:
                created += 1
            done_keys.add(key)
        c.execute(
            """INSERT INTO stock.autopilot_meta(key, value, updated_at) VALUES ('bootstrapped_keys', %s, now())
            ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value, updated_at=now()""",
            (Jsonb(sorted(done_keys)),),
        )
        return created


def load_universe(db, *, fetch_missing_core: bool = True) -> tuple[dict[str, str], dict[str, pd.DataFrame]]:
    """최신 스캔 결과 + 핵심 대형주 + 방어 ETF + 벤치마크 로드."""
    import market
    import scanner

    sectors: dict[str, str] = {**CORE_UNIVERSE, **DEFENSIVE_ETFS}
    with db.pool.connection() as c:
        row = c.execute("SELECT result FROM stock.desk_scan ORDER BY day DESC LIMIT 1").fetchone()
    if row and row[0]:
        for r in row[0].get("rows", []):
            sym = r.get("symbol")
            if sym and r.get("status") not in ("누락",):
                sectors.setdefault(sym, r.get("sector") or "Other")

    frames: dict[str, pd.DataFrame] = {}
    core_and_bench = set(CORE_UNIVERSE) | set(DEFENSIVE_ETFS) | set(BENCHMARKS)
    for sym in sorted(set(sectors) | set(BENCHMARKS)):
        data = db.get("desk:daily:" + sym, 30 * 86400)
        if data:
            df = market.frame(data)
            if not df.empty:
                frames[sym] = df
                continue
        if fetch_missing_core and sym in core_and_bench:
            try:
                df = scanner.history(db, sym)
                if df is not None and not df.empty:
                    frames[sym] = df
            except Exception:
                log.warning("핵심 유니버스 시세 조회 실패: %s", sym)
    return sectors, frames


def _latest_fundamentals(db, symbols: list[str]) -> dict[str, dict[str, Any]]:
    import fundamental_history as fh
    out: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        if sym in DEFENSIVE_ETFS or sym in BENCHMARKS:
            continue
        try:
            events, _ = fh.load(db, sym)
            if events:
                out[sym] = events[-1]
        except Exception:
            log.warning("SEC 재무 조회 실패: %s", sym)
    return out


def _refresh_bot_backtest(db, bot: dict[str, Any], sectors: dict[str, str], frames: dict[str, pd.DataFrame]) -> None:
    spy_df = frames.get("SPY")
    if spy_df is None or spy_df.empty:
        return
    qqq_df = frames.get("QQQ")
    spy_close = spy_df["Close"]
    # 최근 유동성 상위 60종목 + 방어 ETF로 제한해 빠른 백테스트
    ranked: list[tuple[float, str]] = []
    for sym, df in frames.items():
        if sym in BENCHMARKS or sym in DEFENSIVE_ETFS or len(df) < 220:
            continue
        dv = float((df["Close"] * df["Volume"]).tail(20).mean())
        if math.isfinite(dv) and dv >= MIN_DOLLAR_VOL:
            ranked.append((dv, sym))
    ranked.sort(reverse=True)
    selected = [s for _, s in ranked[:BACKTEST_MAX_SYMS]] + [s for s in DEFENSIVE_ETFS if s in frames]
    feat_frames = {sym: compute_features(frames[sym], spy_close) for sym in selected}
    summary, curve = simulate_bot(
        bot["key"], bot["config"], feat_frames, sectors, spy_df, qqq_df,
        capital=bot["capital"], days_limit=BACKTEST_DAYS,
    )
    with db.pool.connection() as c:
        c.execute(
            """UPDATE stock.autopilot_bot
            SET backtest_summary=%s, backtest_curve=%s, backtest_updated_at=now(), updated_at=now()
            WHERE id=%s""",
            (Jsonb(summary), Jsonb(curve), bot["id"]),
        )


def refresh_backtests(db, *, force: bool = False) -> int:
    bootstrap_bots(db)
    with db.pool.connection() as c:
        rows = c.execute(f"SELECT {_BOT_COLS} FROM stock.autopilot_bot ORDER BY id").fetchall()
    now = datetime.now(timezone.utc)
    todo = [
        _bot_row(r) for r in rows
        if force
        or r[11] is None
        or (now - r[11]).total_seconds() > BACKTEST_EVERY_DAYS * 86400
        or not isinstance(r[9], dict)
        or "recent_trades" not in r[9]
    ]
    if not todo:
        return 0
    sectors, frames = load_universe(db, fetch_missing_core=True)
    updated = 0
    for bot in todo:
        try:
            _refresh_bot_backtest(db, bot, sectors, frames)
            updated += 1
        except Exception:
            log.exception("자동매매 백테스트 갱신 실패: %s", bot["key"])
    frames.clear()
    gc.collect()
    return updated


def run_daily_cycle(db) -> dict[str, Any]:
    """모든 활성 봇의 미정산 거래일을 순차 실행한다."""
    import scanner

    if not _lock.acquire(blocking=False):
        return {"skipped": True, "reason": "이미 실행 중"}
    _state_info["running"] = True
    run_id = None
    bots_settled = 0
    orders_filled = 0
    last = scanner.last_session()
    regime = "unknown"
    universe_size = 0
    error_msg: str | None = None
    try:
        bootstrap_bots(db)
        with db.pool.connection() as c:
            bot_rows = c.execute(f"SELECT {_BOT_COLS} FROM stock.autopilot_bot WHERE status='active' ORDER BY id").fetchall()
            bots = [_bot_row(r) for r in bot_rows]
            if not bots:
                return {"bots_settled": 0, "orders_filled": 0, "session_day": last.isoformat()}
            needs_work = False
            for bot in bots:
                prev_row = c.execute(
                    "SELECT day, state FROM stock.autopilot_mark WHERE bot_id=%s ORDER BY day DESC LIMIT 1",
                    (bot["id"],),
                ).fetchone()
                if not prev_row:
                    needs_work = True
                    break
                prev_day, prev_state = prev_row[0], prev_row[1]
                prev_phase = (prev_state or {}).get("phase", "eod")
                if prev_day < last or (prev_day == last and prev_phase != "eod"):
                    needs_work = True
                    break
            if not needs_work:
                return {
                    "skipped": True,
                    "reason": "이미 최신 거래일 정산 완료",
                    "bots_settled": 0,
                    "orders_filled": 0,
                    "session_day": last.isoformat(),
                }
            run_id = c.execute("INSERT INTO stock.autopilot_run(session_day) VALUES (%s) RETURNING id", (last,)).fetchone()[0]

        sectors, frames = load_universe(db, fetch_missing_core=True)
        universe_size = len([s for s in frames if s not in BENCHMARKS])
        spy_df = frames.get("SPY")
        if spy_df is None or spy_df.empty:
            raise ValueError("SPY 시세를 받지 못해 자동매매 정산을 보류합니다.")
        spy_close = spy_df["Close"]
        spy_feat = compute_features(spy_df)
        if str(last) in spy_feat.index:
            regime = detect_regime(_row_to_dict(spy_feat.loc[str(last)]))
        else:
            regime = detect_regime(_row_to_dict(spy_feat.iloc[-1]))

        feat_frames = {sym: compute_features(df, spy_close) for sym, df in frames.items() if sym not in BENCHMARKS and len(df) >= 60}
        raw_cache: dict[str, pd.DataFrame] = {}

        def get_raw(sym: str) -> pd.DataFrame | None:
            if sym not in raw_cache:
                try:
                    raw_cache[sym] = scanner.history(db, sym, adjusted=False)
                except Exception:
                    log.warning("무조정 시세 조회 실패: %s", sym)
                    raw_cache[sym] = pd.DataFrame()
            df = raw_cache[sym]
            return df if df is not None and not df.empty else None

        # 2단계 SEC 재무 보강 (상위 후보 + 보유 종목 한정)
        raw_top_union: set[str] = set()
        last_feats = {
            sym: _row_to_dict(ff.loc[str(last)])
            for sym, ff in feat_frames.items() if str(last) in ff.index
        }
        for b in bots:
            for cnd in score_candidates(b["key"], last_feats, sectors, regime)[:20]:
                raw_top_union.add(cnd["symbol"])
        with db.pool.connection() as c:
            for b in bots:
                pm = c.execute("SELECT state FROM stock.autopilot_mark WHERE bot_id=%s ORDER BY day DESC LIMIT 1", (b["id"],)).fetchone()
                if pm and pm[0]:
                    raw_top_union.update(pm[0].get("positions", {}).keys())
        fundamentals_map = _latest_fundamentals(db, sorted(raw_top_union))

        import autopilot_ai
        import autopilot_learn
        ai_client = autopilot_ai.OpenAIAutoClient.from_env()
        ai_decisions_today: list[dict[str, Any]] = []
        today_filled_orders: list[dict[str, Any]] = []

        def _build_ai_overlay(bot_key: str, d: date, day_feats: dict, day_regime: str, cur_state: dict | None) -> tuple[dict[str, Any] | None, str | None]:
            if not ai_client.enabled:
                return None, "OPENAI_API_KEY 미설정 · 신규 AI 진입 대기"
            pb = autopilot_learn.get_latest_playbook(db, bot_key)
            lessons = pb["lessons"] if pb else None
            positions = (cur_state or {}).get("positions", {})
            cands = score_candidates(bot_key, day_feats, sectors, day_regime, fundamentals_map=fundamentals_map)[:12]
            entry_reviews: dict[str, dict[str, Any]] = {}
            position_watches: dict[str, dict[str, Any]] = {}
            committee_sel: list[str] | None = None
            warn: str | None = None
            try:
                for sym, pos in sorted(positions.items()):
                    ctx = autopilot_ai.build_symbol_context(db, sym, day_feats.get(sym), fundamentals_map.get(sym))
                    watch = autopilot_ai.watch_position(db, ai_client, d, bot_key, sym, pos, day_feats.get(sym), ctx, playbook=lessons)
                    position_watches[sym] = watch
                    ai_decisions_today.append({"symbol": sym, "kind": "position_watch", **watch})

                for cand in cands:
                    sym = cand["symbol"]
                    if sym in positions:
                        continue
                    ctx = autopilot_ai.build_symbol_context(db, sym, day_feats.get(sym), fundamentals_map.get(sym))
                    rev = autopilot_ai.review_candidate(db, ai_client, d, bot_key, cand, ctx, playbook=lessons)
                    entry_reviews[sym] = rev
                    ai_decisions_today.append({"symbol": sym, "kind": "entry_review", **rev})

                if day_regime != "risk_off":
                    approved_pool = [
                        {**c, "ai": entry_reviews[c["symbol"]]}
                        for c in cands
                        if c["symbol"] in entry_reviews and entry_reviews[c["symbol"]].get("decision") != "veto"
                    ]
                    exits_queued = sum(1 for w in position_watches.values() if w.get("action") == "exit")
                    max_new = max(0, int(PRESETS[bot_key]["config"]["max_positions"]) - (len(positions) - exits_queued))
                    if approved_pool and max_new > 0:
                        comm = autopilot_ai.committee_select(db, ai_client, d, bot_key, approved_pool, positions, day_regime, max_new, playbook=lessons)
                        committee_sel = comm.get("selected_symbols")
                        ai_decisions_today.append({"symbol": autopilot_ai.PORTFOLIO_SYMBOL, "kind": "committee", **comm})
            except (autopilot_ai.TokenBudgetExceeded, autopilot_ai.AIUnavailable) as exc:
                warn = f"AI 심의 일부 제한: {exc}"[:200]
                log.warning("AI 오버레이 제한 (%s): %s", bot_key, exc)
            return {
                "entry_reviews": entry_reviews,
                "committee_selected": committee_sel,
                "position_watches": position_watches,
            }, warn

        for bot in bots:
            bid = bot["id"]
            use_ai = bool(bot["config"].get("use_ai"))
            with db.pool.connection() as c:
                prev_row = c.execute(
                    "SELECT day, state FROM stock.autopilot_mark WHERE bot_id=%s ORDER BY day DESC LIMIT 1", (bid,),
                ).fetchone()
            prev_day, prev_state = (prev_row[0], prev_row[1]) if prev_row else (None, None)
            prev_phase = (prev_state or {}).get("phase", "eod") if prev_state else "eod"
            if prev_day == last and prev_phase == "eod":
                continue
            started: datetime = bot["started"]
            start_day = prev_day
            if start_day is None:
                s_date = min(started.astimezone(NY).date(), last)
                sess = scanner.CALENDAR.date_to_session(s_date, direction="previous")
                if sess.date() == started.astimezone(NY).date():
                    sess = scanner.CALENDAR.previous_session(sess)
                start_day = sess.date()
            sessions = scanner.CALENDAR.sessions_in_range(start_day, last)
            todo_days = [
                s.date() for s in sessions
                if prev_day is None or s.date() > prev_day or (s.date() == prev_day and prev_phase == "intraday")
            ]
            if not todo_days:
                continue

            new_marks = []
            bot_orders = []
            bot_warning: str | None = None
            state = prev_state
            kill_reason: str | None = None
            for d in todo_days:
                d_str = d.isoformat()
                day_feats = {
                    sym: _row_to_dict(ff.loc[d_str])
                    for sym, ff in feat_frames.items() if d_str in ff.index
                }
                needed_syms = set((state or {}).get("positions", {}).keys()) | {
                    o["symbol"] for o in (state or {}).get("pending_orders", [])
                }
                exec_bars: dict[str, dict[str, float]] = {}
                for sym in needed_syms:
                    rdf = get_raw(sym)
                    if rdf is not None and d_str in rdf.index:
                        exec_bars[sym] = _bar_dict(rdf.loc[d_str])
                    elif sym in day_feats and day_feats[sym]["open"] and day_feats[sym]["close"]:
                        r = day_feats[sym]
                        exec_bars[sym] = {
                            "open": r["open"], "high": r["high"] or r["close"],
                            "low": r["low"] or r["close"], "close": r["close"],
                            "dividend": 0.0, "split": 0.0,
                        }
                spy_rdf = get_raw("SPY")
                qqq_rdf = get_raw("QQQ")
                spy_bar = _bar_dict(spy_rdf.loc[d_str]) if (spy_rdf is not None and d_str in spy_rdf.index) else None
                qqq_bar = _bar_dict(qqq_rdf.loc[d_str]) if (qqq_rdf is not None and d_str in qqq_rdf.index) else None
                spy_r = _row_to_dict(spy_feat.loc[d_str]) if d_str in spy_feat.index else None
                day_regime = detect_regime(spy_r)
                can_trade = datetime.combine(d, time(9, 30), NY) > started
                ai_overlay = None
                allow_rebalance = True
                if use_ai:
                    if d == last:
                        ai_overlay, bot_warning = _build_ai_overlay(bot["key"], d, day_feats, day_regime, state)
                        if ai_overlay is None:
                            allow_rebalance = False
                    else:
                        allow_rebalance = False
                is_handoff = prev_day is not None and d == prev_day and prev_phase == "intraday"
                mark, d_orders, kill_reason = step_autopilot_day(
                    bot["key"], bot["config"], state, d, exec_bars, day_feats, sectors, day_regime,
                    capital=bot["capital"], spy_bar=spy_bar, qqq_bar=qqq_bar,
                    fundamentals_map=fundamentals_map, ai_overlay=ai_overlay,
                    can_trade=can_trade, allow_rebalance=allow_rebalance,
                    already_opened=bool(is_handoff and (state or {}).get("open_executed")),
                    corp_done=bool(is_handoff and (state or {}).get("corp_split_done")),
                    pre_entered=set((state or {}).get("entered_today") or ()) if is_handoff else None,
                    pre_exited=set((state or {}).get("exited_today") or ()) if is_handoff else None,
                )
                new_marks.append(mark)
                bot_orders.extend(d_orders)
                state = mark["state"]
                if kill_reason is not None:
                    break

            new_status = "halted" if kill_reason else "active"
            with db.pool.connection() as c, c.transaction():
                for m in new_marks:
                    c.execute(
                        """INSERT INTO stock.autopilot_mark(bot_id, day, equity, cash, spy_return, qqq_return, drawdown, regime, state)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (bot_id, day) DO UPDATE SET
                            equity=EXCLUDED.equity, cash=EXCLUDED.cash,
                            spy_return=EXCLUDED.spy_return, qqq_return=EXCLUDED.qqq_return,
                            drawdown=EXCLUDED.drawdown, regime=EXCLUDED.regime, state=EXCLUDED.state
                        WHERE (stock.autopilot_mark.state->>'phase') IS DISTINCT FROM 'eod'""",
                        (bid, m["day"], m["equity"], m["cash"], m["spy_return"], m["qqq_return"],
                         m["drawdown"], m["regime"], Jsonb(m["state"])),
                    )
                for o in bot_orders:
                    c.execute(
                        """INSERT INTO stock.autopilot_order(bot_id, signal_day, fill_day, symbol, side, exit_kind, status, qty, open_px, fill_px, fee, pnl, pnl_pct, reason, score_detail)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (bot_id, fill_day, symbol, side) DO NOTHING""",
                        (bid, o["signal_day"], o["fill_day"], o["symbol"], o["side"], o["exit_kind"],
                         o["status"], o["qty"], o["open_px"], o["fill_px"], o["fee"], o["pnl"],
                         o["pnl_pct"], o["reason"], Jsonb(o["score_detail"]) if o.get("score_detail") is not None else None),
                    )
                c.execute(
                    "UPDATE stock.autopilot_bot SET status=%s, halt_reason=%s, warning=%s, updated_at=now() WHERE id=%s",
                    (new_status, kill_reason, bot_warning, bid),
                )

            bots_settled += 1
            filled = [o for o in bot_orders if o["side"] in ("buy", "sell") and o["status"] == "filled"]
            orders_filled += len(filled)
            today_filled_orders.extend([{"bot": bot["name"], **o} for o in filled])
            if kill_reason:
                scanner.notify(db, f"자동매매 킬스위치 · {bot['name']}", kill_reason)
            elif filled:
                lines = [
                    f"{o['fill_day']} {o['symbol']} {'매수' if o['side'] == 'buy' else '매도'} {o['qty']}주 @ ${o['fill_px']:.2f} ({o['reason']})"
                    for o in filled[:8]
                ]
                scanner.notify(db, f"자동매매 체결 · {bot['name']}", "\n".join(lines))

        if ai_client.enabled:
            try:
                ov = overview()
                autopilot_ai.generate_daily_briefing(
                    db, ai_client, last, regime, ov["bots"], ai_decisions_today, today_filled_orders,
                )
            except Exception as exc:
                log.warning("일일 AI 브리핑 생성 건너뜀: %r", exc)

        return {
            "session_day": last.isoformat(), "universe_size": universe_size,
            "regime": regime, "bots_settled": bots_settled, "orders_filled": orders_filled,
        }
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"[:300]
        log.exception("완전 자동매매 일일 사이클 실패")
        return {"error": error_msg, "bots_settled": bots_settled, "orders_filled": orders_filled}
    finally:
        if run_id is not None:
            try:
                with db.pool.connection() as c:
                    c.execute(
                        """UPDATE stock.autopilot_run
                        SET finished_at=now(), universe_size=%s, regime=%s, bots_settled=%s, orders_filled=%s, error=%s
                        WHERE id=%s""",
                        (universe_size, regime, bots_settled, orders_filled, error_msg, run_id),
                    )
            except Exception:
                log.warning("autopilot_run 기록 실패")
        _state_info.update(
            running=False,
            last_run=datetime.now(timezone.utc).isoformat(),
            last_error=error_msg,
        )
        _lock.release()
        gc.collect()


def _fetch_intraday_agg(symbol: str, today: date, now_utc: datetime) -> dict[str, float] | None:
    import scanner

    try:
        df = scanner._minutes(symbol, pd.Timestamp(now_utc), period="2d")
        if df is None or df.empty:
            return None
        ny_idx = df.index.tz_convert(NY)
        sub = df.loc[ny_idx.date == today]
        if sub.empty:
            return None
        return {
            "open": float(sub["Open"].iloc[0]),
            "high": float(sub["High"].max()),
            "low": float(sub["Low"].min()),
            "close": float(sub["Close"].iloc[-1]),
        }
    except Exception:
        log.warning("장중 5분봉 조회 실패: %s", symbol)
        return None


def _apply_intraday_split_if_needed(
    symbol: str, pos: dict[str, Any], open_px: float, prev_close: float | None, today: date,
) -> tuple[float, float] | None:
    """개장 시가가 전일 종가 대비 40% 이상 급락했을 때만 당일 액면분할 여부를 확인한다."""
    if not prev_close or prev_close <= 0 or open_px > 0.6 * prev_close:
        return None
    try:
        import yfinance as yf
        splits = yf.Ticker(symbol).splits
        if splits is None or splits.empty:
            return None
        idx_dates = splits.index.tz_convert(NY).date if splits.index.tz is not None else splits.index.date
        hit = splits.loc[idx_dates == today]
        if hit.empty:
            return None
        split_f = float(hit.iloc[-1])
        if split_f <= 0 or split_f == 1.0:
            return None
        ratio = _d(split_f)
        old_qty = int(pos["qty"])
        exact = Decimal(old_qty) * ratio
        new_qty = int(exact)
        cash_in_lieu = float((exact - new_qty) * _d(open_px))
        if new_qty > 0:
            old_cost = _d(pos["cost_basis"])
            basis_kept = old_cost * (Decimal(new_qty) / exact)
            pos["qty"] = new_qty
            pos["cost_basis"] = str(basis_kept)
            pos["avg_cost"] = str(basis_kept / new_qty)
            pos["entry_px"] = str(_d(pos["entry_px"]) / ratio)
            pos["entry_atr"] = str(_d(pos["entry_atr"]) / ratio)
            pos["high"] = str(_d(pos["high"]) / ratio)
            pos["stop_px"] = str(_d(pos["stop_px"]) / ratio)
            pos["target_px"] = str(_d(pos["target_px"]) / ratio)
            if pos.get("trailing_px") is not None:
                pos["trailing_px"] = str(_d(pos["trailing_px"]) / ratio)
        return split_f, cash_in_lieu
    except Exception:
        log.warning("장중 액면분할 확인 실패: %s", symbol)
        return None


def _next_checkpoint(now_ny: datetime) -> str | None:
    hhmm = now_ny.strftime("%H:%M")
    for cp in INTRADAY_CHECKPOINTS:
        if hhmm < cp:
            return cp
    return None


def run_intraday_cycle(db) -> dict[str, Any]:
    """미국 정규장 중 5분 주기 실시간 시가 체결·브래킷 감시(토큰 0) + 6회 AI 체크포인트 + 급락 긴급 감시."""
    import scanner

    now_utc = datetime.now(timezone.utc)
    now_ny = now_utc.astimezone(NY)
    today = now_ny.date()
    try:
        is_sess = bool(scanner.CALENDAR.is_session(today))
    except Exception:
        is_sess = False
    if not is_sess:
        _state_info.update(market_open=False, next_checkpoint=INTRADAY_CHECKPOINTS[0])
        return {"skipped": True, "reason": "휴장일"}

    sess_open = scanner.CALENDAR.session_open(today).to_pydatetime()
    sess_close = scanner.CALENDAR.session_close(today).to_pydatetime()
    open_ready = sess_open + timedelta(minutes=5)
    market_open = open_ready <= now_utc < sess_close
    _state_info.update(
        market_open=market_open,
        intraday_session=today.isoformat(),
        next_checkpoint=_next_checkpoint(now_ny) if market_open else INTRADAY_CHECKPOINTS[0],
    )
    if not market_open:
        return {"skipped": True, "reason": "장외 시간"}

    if not _lock.acquire(blocking=False):
        return {"skipped": True, "reason": "이미 실행 중"}

    _state_info["running"] = True
    orders_filled = 0
    ai_calls = 0
    try:
        with db.pool.connection() as c:
            bot_rows = c.execute(f"SELECT {_BOT_COLS} FROM stock.autopilot_bot WHERE status='active' ORDER BY id").fetchall()
            bots = [_bot_row(r) for r in bot_rows]
            if not bots:
                return {"skipped": True, "reason": "활성 봇 없음"}
            latest_marks: dict[int, tuple[date, str, dict[str, Any]]] = {}
            needed_syms: set[str] = set(BENCHMARKS)
            for b in bots:
                pm = c.execute(
                    "SELECT day, regime, state FROM stock.autopilot_mark WHERE bot_id=%s ORDER BY day DESC LIMIT 1",
                    (b["id"],),
                ).fetchone()
                if not pm or not pm[2]:
                    continue
                if pm[0] == today and pm[2].get("phase") == "eod":
                    continue
                latest_marks[b["id"]] = (pm[0], pm[1], pm[2])
                needed_syms.update((pm[2].get("positions") or {}).keys())
                needed_syms.update(o["symbol"] for o in (pm[2].get("pending_orders") or []))

        if not latest_marks:
            return {"skipped": True, "reason": "오늘 정산 대상 봇 없음"}

        bars: dict[str, dict[str, float]] = {}
        for sym in sorted(needed_syms):
            agg = _fetch_intraday_agg(sym, today, now_utc)
            if agg:
                bars[sym] = agg

        if not bars:
            return {"skipped": True, "reason": "장중 5분봉 수신 대기"}

        spy_bar = bars.get("SPY")
        qqq_bar = bars.get("QQQ")
        sectors = {**CORE_UNIVERSE, **DEFENSIVE_ETFS}

        import autopilot_ai
        ai_client = autopilot_ai.OpenAIAutoClient.from_env()
        hhmm = now_ny.strftime("%H:%M")
        due_slots = [cp for cp in INTRADAY_CHECKPOINTS if hhmm >= cp]

        for bot in bots:
            bid = bot["id"]
            if bid not in latest_marks:
                continue
            prev_day, prev_regime, raw_state = latest_marks[bid]
            state = dict(raw_state)
            same_day = state.get("phase") == "intraday" and state.get("intraday_day") == today.isoformat()
            done_cps = list(state.get("intraday_checkpoints_done") or []) if same_day else []
            alert_ts = dict(state.get("ai_alert_ts") or {}) if same_day else {}
            prev_closes = state.get("closes") or {}
            can_trade = sess_open > bot["started"]

            # 보유 종목 개장 급락 시 액면분할 확인
            split_orders: list[dict[str, Any]] = []
            corp_split_done = bool(state.get("corp_split_done")) if same_day else False
            if not corp_split_done and state.get("positions"):
                pos_copy = {s: dict(p) for s, p in state["positions"].items()}
                cash_dec = _d(state["cash"])
                for s in list(pos_copy):
                    b_bar = bars.get(s)
                    if not b_bar:
                        continue
                    prev_c = _finite(prev_closes.get(s))
                    res = _apply_intraday_split_if_needed(s, pos_copy[s], b_bar["open"], prev_c, today)
                    if res:
                        split_f, cash_in_lieu = res
                        cash_dec += _d(cash_in_lieu)
                        corp_split_done = True
                        split_orders.append({
                            "signal_day": today.isoformat(), "fill_day": today.isoformat(),
                            "symbol": s, "side": "split", "exit_kind": None, "status": "filled",
                            "qty": 0, "open_px": _f(b_bar["open"], 4), "fill_px": _f(b_bar["open"], 4),
                            "fee": 0.0, "pnl": _f(cash_in_lieu, 2), "pnl_pct": None,
                            "reason": f"장중 액면분할 {split_f:g}:1 반영", "score_detail": None,
                        })
                if split_orders:
                    state["positions"] = pos_copy
                    state["cash"] = str(cash_dec)
                    state["corp_split_done"] = True

            # AI 체크포인트 + 급락(-3%) 긴급 감시 (AI 봇 한정)
            open_gate_reviews: dict[str, dict[str, Any]] = {}
            ai_watches: dict[str, dict[str, Any]] = {}
            bot_warning = bot["warning"]
            if bool(bot["config"].get("use_ai")) and ai_client.enabled:
                import autopilot_learn
                pb = autopilot_learn.get_latest_playbook(db, bot["key"])
                lessons = pb["lessons"] if pb else None
                pending_buys = [o for o in (state.get("pending_orders") or []) if o.get("side") == "buy"]
                positions = state.get("positions") or {}
                pending_due = [cp for cp in due_slots if cp not in done_cps]
                if pending_due:
                    active_slot = pending_due[-1]
                    try:
                        if active_slot == "09:35" and not (same_day and state.get("open_executed")):
                            for o in pending_buys:
                                sym = o["symbol"]
                                if sym not in bars:
                                    continue
                                ctx = autopilot_ai.build_symbol_context(db, sym, None, None, intraday_news_ttl=1800)
                                prev_c = _finite(prev_closes.get(sym))
                                rev = autopilot_ai.review_open_gate(
                                    db, ai_client, today, active_slot, bot["key"], o, bars[sym]["open"], prev_c, ctx,
                                    playbook=lessons,
                                )
                                open_gate_reviews[sym] = rev
                                ai_calls += 1
                        if positions:
                            for sym, pos in sorted(positions.items()):
                                if sym not in bars:
                                    continue
                                ctx = autopilot_ai.build_symbol_context(db, sym, None, None, intraday_news_ttl=1800)
                                watch = autopilot_ai.watch_position_intraday(
                                    db, ai_client, today, active_slot, bot["key"], sym, pos, bars[sym], ctx,
                                    trigger="scheduled", playbook=lessons,
                                )
                                ai_watches[sym] = watch
                                ai_calls += 1
                        for cp in pending_due:
                            if cp not in done_cps:
                                done_cps.append(cp)
                    except (autopilot_ai.TokenBudgetExceeded, autopilot_ai.AIUnavailable) as exc:
                        bot_warning = f"장중 AI 점검 제한: {exc}"[:200]
                        log.warning("장중 AI 점검 제한 (%s): %s", bot["key"], exc)

                # 급락(-3%) 긴급 감시 (60분 쿨다운)
                for sym, pos in sorted(positions.items()):
                    if sym in ai_watches or sym not in bars:
                        continue
                    b_bar = bars[sym]
                    op = b_bar["open"]
                    cl = b_bar["close"]
                    entry_px = _finite(pos.get("entry_px")) or op
                    day_chg = (cl / op - 1.0) * 100.0 if op > 0 else 0.0
                    entry_chg = (cl / entry_px - 1.0) * 100.0 if entry_px > 0 else 0.0
                    if day_chg > INTRADAY_DROP_ALERT_PCT and entry_chg > INTRADAY_DROP_ALERT_PCT:
                        continue
                    last_iso = alert_ts.get(sym)
                    if last_iso:
                        try:
                            elapsed_min = (now_utc - datetime.fromisoformat(last_iso)).total_seconds() / 60.0
                            if elapsed_min < INTRADAY_ALERT_COOLDOWN_MIN:
                                continue
                        except ValueError:
                            pass
                    try:
                        slot_tag = now_ny.strftime("%H:%M")
                        ctx = autopilot_ai.build_symbol_context(db, sym, None, None, intraday_news_ttl=900)
                        watch = autopilot_ai.watch_position_intraday(
                            db, ai_client, today, slot_tag, bot["key"], sym, pos, b_bar, ctx,
                            trigger="drop_alert", playbook=lessons,
                        )
                        ai_watches[sym] = watch
                        alert_ts[sym] = now_utc.isoformat()
                        ai_calls += 1
                    except (autopilot_ai.TokenBudgetExceeded, autopilot_ai.AIUnavailable) as exc:
                        bot_warning = f"장중 긴급 AI 감시 제한: {exc}"[:200]
                        break

            state["intraday_checkpoints_done"] = done_cps
            state["ai_alert_ts"] = alert_ts

            mark, d_orders, kill_reason = step_autopilot_intraday(
                bot["key"], bot["config"], state, today, bars, sectors, prev_regime,
                capital=bot["capital"], spy_bar=spy_bar, qqq_bar=qqq_bar,
                open_gate_reviews=open_gate_reviews, ai_watches=ai_watches,
                can_trade=can_trade, now_iso=now_utc.isoformat(),
            )
            all_orders = [*split_orders, *d_orders]
            new_status = "halted" if kill_reason else "active"
            with db.pool.connection() as c, c.transaction():
                c.execute(
                    """INSERT INTO stock.autopilot_mark(bot_id, day, equity, cash, spy_return, qqq_return, drawdown, regime, state)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (bot_id, day) DO UPDATE SET
                        equity=EXCLUDED.equity, cash=EXCLUDED.cash,
                        spy_return=EXCLUDED.spy_return, qqq_return=EXCLUDED.qqq_return,
                        drawdown=EXCLUDED.drawdown, regime=EXCLUDED.regime, state=EXCLUDED.state
                    WHERE (stock.autopilot_mark.state->>'phase') IS DISTINCT FROM 'eod'""",
                    (bid, mark["day"], mark["equity"], mark["cash"], mark["spy_return"], mark["qqq_return"],
                     mark["drawdown"], mark["regime"], Jsonb(mark["state"])),
                )
                for o in all_orders:
                    c.execute(
                        """INSERT INTO stock.autopilot_order(bot_id, signal_day, fill_day, symbol, side, exit_kind, status, qty, open_px, fill_px, fee, pnl, pnl_pct, reason, score_detail)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (bot_id, fill_day, symbol, side) DO NOTHING""",
                        (bid, o["signal_day"], o["fill_day"], o["symbol"], o["side"], o["exit_kind"],
                         o["status"], o["qty"], o["open_px"], o["fill_px"], o["fee"], o["pnl"],
                         o["pnl_pct"], o["reason"], Jsonb(o["score_detail"]) if o.get("score_detail") is not None else None),
                    )
                c.execute(
                    "UPDATE stock.autopilot_bot SET status=%s, halt_reason=%s, warning=%s, updated_at=now() WHERE id=%s",
                    (new_status, kill_reason, bot_warning, bid),
                )

            if bool(bot["config"].get("use_ai")):
                _state_info["completed_checkpoints"] = list(done_cps)

            filled = [o for o in all_orders if o["side"] in ("buy", "sell") and o["status"] == "filled"]
            orders_filled += len(filled)
            if kill_reason:
                scanner.notify(db, f"장중 킬스위치 · {bot['name']}", kill_reason)
            elif filled:
                lines = [
                    f"{o['fill_day']} {o['symbol']} {'매수' if o['side'] == 'buy' else '매도'} {o['qty']}주 @ ${o['fill_px']:.2f} ({o['reason']})"
                    for o in filled[:8]
                ]
                scanner.notify(db, f"장중 체결 · {bot['name']}", "\n".join(lines))

        _state_info["last_intraday_run"] = now_utc.isoformat()
        return {"session_day": today.isoformat(), "orders_filled": orders_filled, "ai_calls": ai_calls}
    except Exception as exc:
        log.exception("장중 자동매매 사이클 실패")
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}
    finally:
        _state_info["running"] = False
        _lock.release()


async def loop():
    await asyncio.sleep(30)
    import autopilot_learn
    while True:
        try:
            db = _db()
            await asyncio.to_thread(run_daily_cycle, db)
            await asyncio.to_thread(run_intraday_cycle, db)
            await asyncio.to_thread(refresh_backtests, db, force=False)
            await asyncio.to_thread(autopilot_learn.run_scheduled_learning, db)
        except Exception:
            log.exception("완전 자동매매 백그라운드 루프 오류")
        await asyncio.sleep(300)


def _summarize_bot(bot: dict[str, Any], last_mark, days_count: int, min_dd: float, stats: tuple) -> dict[str, Any]:
    capital = bot["capital"]
    total_fills, closed_sells, win_sells = stats
    if last_mark:
        day, equity, cash, spy_ret, qqq_ret, _, regime, state = last_mark
        equity_f = float(equity)
        cash_f = float(cash)
        live_ret = equity_f / capital - 1.0
        live_cagr = (equity_f / capital) ** (252 / max(days_count, 1)) - 1.0 if days_count >= 20 and equity_f > 0 else None
        vs_spy = live_ret - spy_ret if spy_ret is not None else None
        open_positions = len(state.get("positions", {}))
        pending = state.get("pending_orders", [])
        last_day = day.isoformat()
    else:
        equity_f = cash_f = capital
        live_ret = live_cagr = spy_ret = qqq_ret = vs_spy = None
        open_positions = 0
        pending = []
        last_day = None
        regime = "risk_on"
    return {
        "id": bot["id"], "key": bot["key"], "name": bot["name"], "description": bot["description"],
        "capital": capital, "config": bot["config"], "status": bot["status"],
        "halt_reason": bot["halt_reason"], "warning": bot["warning"],
        "started": bot["started"].astimezone(NY).date().isoformat(),
        "last_day": last_day, "days_elapsed": int(days_count), "regime": regime,
        "equity": round(equity_f, 2), "cash": round(cash_f, 2),
        "live_ret": _f(live_ret, 6), "live_cagr": _f(live_cagr, 6), "live_mdd": _f(min_dd, 6),
        "spy_ret": _f(spy_ret, 6), "qqq_ret": _f(qqq_ret, 6), "vs_spy": _f(vs_spy, 6),
        "trades": int(total_fills), "closed_sells": int(closed_sells),
        "live_win_rate": _f(win_sells / closed_sells, 4) if closed_sells > 0 else None,
        "open_positions": open_positions, "pending_count": len(pending),
        "pending_preview": [{"symbol": o["symbol"], "side": o["side"]} for o in pending],
        "backtest_summary": bot["backtest_summary"],
        "backtest_updated_at": bot["backtest_updated_at"].isoformat() if bot["backtest_updated_at"] else None,
    }


def _live_trades(c, bot_id: int, state: dict, limit: int = 400) -> list[dict]:
    fill_rows = c.execute(
        """SELECT signal_day, fill_day, symbol, side, exit_kind, status, qty, open_px, fill_px, fee, pnl, pnl_pct, reason
        FROM stock.autopilot_order
        WHERE bot_id=%s AND status='filled' AND side IN ('buy','sell')
        ORDER BY fill_day DESC, id DESC LIMIT %s""",
        (bot_id, limit),
    ).fetchall()
    fills_asc = [
        {
            "signal_day": o[0].isoformat(), "fill_day": o[1].isoformat(),
            "symbol": o[2], "side": o[3], "exit_kind": o[4], "status": o[5],
            "qty": int(o[6]), "open_px": _f(o[7], 4), "fill_px": _f(o[8], 4),
            "fee": _f(o[9], 4), "pnl": _f(o[10], 2), "pnl_pct": _f(o[11], 6),
            "reason": o[12] or "",
        }
        for o in reversed(fill_rows)
    ]
    return _pair_round_trips(fills_asc, state.get("positions"))


def _preview_prices(c, bots: list[dict]) -> dict:
    # 일봉을 한 번에 읽고 같은 종목을 여러 전략에서 공유한다.
    prefix = "desk:raw_daily:"
    keys = {prefix + trade["symbol"] for bot in bots for trade in bot["chart_trades"]}
    if not keys:
        return {}
    rows = c.execute(
        """SELECT key, jsonb_path_query_array(payload, '$.t[last - 89 to last]'),
                       jsonb_path_query_array(payload, '$.c[last - 89 to last]')
        FROM stock.cache
        WHERE key = ANY(%s) AND fetched_at > now() - interval '30 days'""",
        (list(keys),),
    ).fetchall()
    return {
        key[len(prefix):]: [(day, price) for day, price in zip(days, prices) if price is not None]
        for key, days, prices in rows if days and prices
    }


@router.get("/autopilot")
def overview():
    db = _db()
    with db.pool.connection() as c:
        rows = c.execute(f"SELECT {_BOT_COLS} FROM stock.autopilot_bot ORDER BY id").fetchall()
        bots_out = []
        for r in rows:
            bot = _bot_row(r)
            bid = bot["id"]
            last_mark = c.execute(
                """SELECT day, equity, cash, spy_return, qqq_return, drawdown, regime, state
                FROM stock.autopilot_mark WHERE bot_id=%s ORDER BY day DESC LIMIT 1""",
                (bid,),
            ).fetchone()
            days_count, min_dd = c.execute(
                "SELECT count(*), COALESCE(min(drawdown), 0) FROM stock.autopilot_mark WHERE bot_id=%s", (bid,),
            ).fetchone()
            stats = c.execute(
                """SELECT
                    count(*) FILTER (WHERE side IN ('buy','sell') AND status='filled'),
                    count(*) FILTER (WHERE side='sell' AND status='filled'),
                    count(*) FILTER (WHERE side='sell' AND status='filled' AND pnl > 0)
                FROM stock.autopilot_order WHERE bot_id=%s""",
                (bid,),
            ).fetchone()
            summary = _summarize_bot(bot, last_mark, int(days_count), float(min_dd), stats)
            trades = _live_trades(c, bid, last_mark[7] if last_mark else {}, limit=100)
            summary["chart_trades"] = trades[:summary["open_positions"] + 12]
            bots_out.append(summary)
        chart_prices = _preview_prices(c, bots_out)
        last_run = c.execute(
            """SELECT started_at, finished_at, session_day, universe_size, regime, bots_settled, orders_filled, error
            FROM stock.autopilot_run ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        recent_rows = c.execute(
            """SELECT o.bot_id, b.name, o.signal_day, o.fill_day, o.symbol, o.side,
                o.exit_kind, o.status, o.qty, o.open_px, o.fill_px, o.fee, o.pnl, o.pnl_pct, o.reason
            FROM stock.autopilot_order o
            JOIN stock.autopilot_bot b ON b.id = o.bot_id
            ORDER BY o.fill_day DESC, o.id DESC LIMIT 30"""
        ).fetchall()
    run_info = None
    if last_run:
        run_info = {
            "started_at": last_run[0].isoformat(),
            "finished_at": last_run[1].isoformat() if last_run[1] else None,
            "session_day": last_run[2].isoformat() if last_run[2] else None,
            "universe_size": last_run[3],
            "regime": last_run[4],
            "bots_settled": last_run[5],
            "orders_filled": last_run[6],
            "error": last_run[7],
        }
    recent_orders = [
        {
            "bot_id": o[0],
            "bot_name": o[1],
            "signal_day": o[2].isoformat() if hasattr(o[2], "isoformat") else str(o[2]),
            "fill_day": o[3].isoformat() if hasattr(o[3], "isoformat") else str(o[3]),
            "symbol": o[4],
            "side": o[5],
            "exit_kind": o[6],
            "status": o[7],
            "qty": int(o[8]),
            "open_px": _f(o[9], 4),
            "fill_px": _f(o[10], 4),
            "fee": _f(o[11], 4),
            "pnl": _f(o[12], 2),
            "pnl_pct": _f(o[13], 6),
            "reason": o[14] or "",
        }
        for o in recent_rows
    ]
    import autopilot_ai
    ai_bot = next((b for b in bots_out if b["config"].get("use_ai")), None)
    completed_cps = list(_state_info.get("completed_checkpoints") or [])
    if ai_bot and _state_info.get("intraday_session"):
        with db.pool.connection() as c:
            row = c.execute(
                "SELECT state->'intraday_checkpoints_done' FROM stock.autopilot_mark WHERE bot_id=%s AND day=%s",
                (ai_bot["id"], _state_info["intraday_session"]),
            ).fetchone()
        if row and isinstance(row[0], list):
            completed_cps = row[0]
    intraday_info = {
        "market_open": bool(_state_info.get("market_open")),
        "session_day": _state_info.get("intraday_session"),
        "checkpoints": list(INTRADAY_CHECKPOINTS),
        "completed_checkpoints": completed_cps,
        "next_checkpoint": _state_info.get("next_checkpoint"),
        "last_tick_at": _state_info.get("last_intraday_run"),
    }
    return {
        "bots": bots_out,
        "chart_prices": chart_prices,
        "last_run": run_info,
        "running": bool(_state_info["running"]),
        "regime": run_info["regime"] if run_info and run_info["regime"] else (bots_out[0]["regime"] if bots_out else "risk_on"),
        "ai_status": autopilot_ai.get_usage_today(db),
        "briefing": autopilot_ai.get_latest_briefing(db),
        "recent_orders": recent_orders,
        "intraday": intraday_info,
    }


def _bot_detail(db, bot_id: int) -> dict[str, Any]:
    with db.pool.connection() as c:
        row = c.execute(f"SELECT {_BOT_COLS} FROM stock.autopilot_bot WHERE id=%s", (bot_id,)).fetchone()
        if not row:
            raise HTTPException(404, "자동매매 봇을 찾을 수 없습니다.")
        bot = _bot_row(row)
        marks = c.execute(
            """SELECT day, equity, cash, spy_return, qqq_return, drawdown, regime, state
            FROM stock.autopilot_mark WHERE bot_id=%s ORDER BY day""",
            (bot_id,),
        ).fetchall()
        orders = c.execute(
            """SELECT id, signal_day, fill_day, symbol, side, exit_kind, status, qty, open_px, fill_px, fee, pnl, pnl_pct, reason, score_detail
            FROM stock.autopilot_order WHERE bot_id=%s ORDER BY fill_day DESC, id DESC LIMIT 200""",
            (bot_id,),
        ).fetchall()
        live_trades = _live_trades(c, bot_id, marks[-1][7] if marks else {})
    total_fills = sum(1 for o in orders if o[4] in ("buy", "sell") and o[6] == "filled")
    closed_sells = sum(1 for o in orders if o[4] == "sell" and o[6] == "filled")
    win_sells = sum(1 for o in orders if o[4] == "sell" and o[6] == "filled" and o[11] is not None and float(o[11]) > 0)
    min_dd = min((float(m[5]) for m in marks), default=0.0)
    summary = _summarize_bot(bot, marks[-1] if marks else None, len(marks), min_dd, (total_fills, closed_sells, win_sells))

    live_marks = [
        {
            "day": m[0].isoformat(), "equity": _f(m[1], 2), "cash": _f(m[2], 2),
            "spy_return": _f(m[3], 6), "qqq_return": _f(m[4], 6), "drawdown": _f(m[5], 6), "regime": m[6],
        }
        for m in marks
    ]
    positions_out = []
    pending_out = []
    top_candidates = []
    if marks:
        state = marks[-1][7]
        pending_out = state.get("pending_orders", [])
        top_candidates = state.get("top_candidates", [])
        ts_days = int(bot["config"].get("time_stop_days", 30))
        for sym, pos in sorted(state.get("positions", {}).items()):
            cost_basis = float(pos["cost_basis"])
            mv = float(pos["market_value"])
            unrealized = mv - cost_basis
            hd = int(pos.get("hold_days", 1))
            positions_out.append({
                "symbol": sym,
                "sector": pos.get("sector", "Other"),
                "qty": int(pos["qty"]),
                "avg_cost": _f(pos["avg_cost"], 4),
                "entry_px": _f(pos["entry_px"], 4),
                "entry_day": pos.get("entry_day"),
                "close": _f(pos["close"], 4),
                "high": _f(pos["high"], 4),
                "market_value": _f(mv, 2),
                "unrealized": _f(unrealized, 2),
                "unrealized_pct": _f(unrealized / cost_basis if cost_basis > 0 else None, 6),
                "stop_px": _f(pos["stop_px"], 4),
                "target_px": _f(pos["target_px"], 4),
                "trailing_px": _f(pos["trailing_px"], 4) if pos.get("trailing_px") is not None else None,
                "hold_days": hd,
                "time_stop_days": ts_days,
                "entry_reason": pos.get("entry_reason", ""),
                "score_detail": pos.get("score_detail"),
            })
    orders_out = [
        {
            "id": o[0], "signal_day": o[1].isoformat(), "fill_day": o[2].isoformat(),
            "symbol": o[3], "side": o[4], "exit_kind": o[5], "status": o[6],
            "qty": float(o[7]), "open_px": _f(o[8], 4), "fill_px": _f(o[9], 4),
            "fee": _f(o[10], 4), "pnl": _f(o[11], 2), "pnl_pct": _f(o[12], 6),
            "reason": o[13], "score_detail": o[14],
        }
        for o in orders
    ]
    import autopilot_ai
    return {
        "bot": summary,
        "live_marks": live_marks,
        "positions": positions_out,
        "pending_orders": pending_out,
        "top_candidates": top_candidates,
        "orders": orders_out,
        "live_trades": live_trades,
        "live_exit_breakdown": _exit_breakdown(orders_out),
        "ai_decisions": autopilot_ai.get_recent_decisions(db, bot["key"]),
        "backtest_summary": bot["backtest_summary"],
        "backtest_curve": bot["backtest_curve"] or [],
    }


@router.get("/autopilot/chart/{symbol}")
def get_chart(symbol: str, adjusted: bool = True, days: int = 820):
    import market
    import scanner

    try:
        sym = market.clean_symbol(symbol)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    db = _db()
    limit = max(60, min(1500, int(days)))
    used_adjusted = adjusted
    df = pd.DataFrame()

    if not adjusted:
        raw_data = db.get("desk:raw_daily:" + sym, 30 * 86400)
        if raw_data:
            df = scanner._raw_frame(raw_data)
        if df.empty:
            try:
                df = scanner.history(db, sym, adjusted=False)
            except Exception:
                log.warning("무조정 차트 시세 조회 실패, 조정가로 대체: %s", sym)
        if df.empty:
            used_adjusted = True

    if df.empty:
        adj_data = db.get("desk:daily:" + sym, 30 * 86400)
        if adj_data:
            df = market.frame(adj_data)
        if df.empty:
            try:
                df = scanner.history(db, sym, adjusted=True)
            except Exception:
                log.warning("조정 차트 시세 조회 실패: %s", sym)

    if df is None or df.empty:
        raise HTTPException(404, f"{sym} 일봉 시세를 불러올 수 없습니다.")

    df = df.sort_index()
    close_full = df["Close"].astype(float)
    sma50_full = close_full.rolling(50, min_periods=50).mean()
    sma200_full = close_full.rolling(200, min_periods=200).mean()

    sub = df.tail(limit)
    s50_sub = sma50_full.reindex(sub.index)
    s200_sub = sma200_full.reindex(sub.index)
    ts = [int(pd.Timestamp(t).timestamp()) for t in sub.index]

    return {
        "symbol": sym,
        "adjusted": used_adjusted,
        "as_of": str(sub.index[-1].date()),
        "candles": [
            [t, round(float(o), 4), round(float(h), 4), round(float(l), 4), round(float(cl), 4), float(v)]
            for t, o, h, l, cl, v in zip(ts, sub["Open"], sub["High"], sub["Low"], sub["Close"], sub["Volume"])
        ],
        "sma50": [[t, round(float(v), 4)] for t, v in zip(ts, s50_sub) if pd.notna(v)],
        "sma200": [[t, round(float(v), 4)] for t, v in zip(ts, s200_sub) if pd.notna(v)],
    }


@router.get("/autopilot/bots/{bot_id}")
def get_bot(bot_id: int):
    return _bot_detail(_db(), bot_id)


@router.post("/autopilot/bots/{bot_id}/status")
def update_bot_status(bot_id: int, body: StatusUpdate):
    db = _db()
    with db.pool.connection() as c:
        if body.status == "active":
            row = c.execute(
                "UPDATE stock.autopilot_bot SET status='active', halt_reason=NULL, updated_at=now() WHERE id=%s RETURNING id",
                (bot_id,),
            ).fetchone()
        else:
            row = c.execute(
                "UPDATE stock.autopilot_bot SET status='paused', updated_at=now() WHERE id=%s RETURNING id",
                (bot_id,),
            ).fetchone()
    if not row:
        raise HTTPException(404, "자동매매 봇을 찾을 수 없습니다.")
    return _bot_detail(db, bot_id)


@router.post("/autopilot/run")
async def trigger_run():
    res = await asyncio.to_thread(run_daily_cycle, _db())
    intra = await asyncio.to_thread(run_intraday_cycle, _db())
    return {"result": res, "intraday": intra, "overview": await asyncio.to_thread(overview)}


@router.post("/autopilot/backtest")
async def trigger_backtest():
    updated = await asyncio.to_thread(refresh_backtests, _db(), force=True)
    return {"updated": updated, "overview": await asyncio.to_thread(overview)}


@router.get("/autopilot/learning")
def get_learning():
    import autopilot_learn
    return autopilot_learn.learning_overview(_db())


@router.post("/autopilot/learning/review")
async def trigger_learning_review():
    import autopilot_learn
    db = _db()
    res = await asyncio.to_thread(autopilot_learn.refresh_ai_playbook, db, force=True)
    return {"result": res, "learning": await asyncio.to_thread(autopilot_learn.learning_overview, db)}


@router.post("/autopilot/learning/propose")
async def trigger_learning_propose():
    import autopilot_learn
    db = _db()
    res = await asyncio.to_thread(autopilot_learn.evaluate_param_proposals, db, force=True)
    return {"result": res, "learning": await asyncio.to_thread(autopilot_learn.learning_overview, db)}


@router.post("/autopilot/proposals/{proposal_id}/apply")
async def apply_learning_proposal(proposal_id: int):
    import autopilot_learn
    db = _db()
    try:
        prop = await asyncio.to_thread(autopilot_learn.apply_proposal, db, proposal_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "proposal": prop,
        "learning": await asyncio.to_thread(autopilot_learn.learning_overview, db),
        "overview": await asyncio.to_thread(overview),
    }


@router.post("/autopilot/proposals/{proposal_id}/reject")
async def reject_learning_proposal(proposal_id: int):
    import autopilot_learn
    db = _db()
    try:
        prop = await asyncio.to_thread(autopilot_learn.reject_proposal, db, proposal_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"proposal": prop, "learning": await asyncio.to_thread(autopilot_learn.learning_overview, db)}


@router.post("/autopilot/proposals/{proposal_id}/rollback")
async def rollback_learning_proposal(proposal_id: int):
    import autopilot_learn
    db = _db()
    try:
        prop = await asyncio.to_thread(autopilot_learn.rollback_proposal, db, proposal_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {
        "proposal": prop,
        "learning": await asyncio.to_thread(autopilot_learn.learning_overview, db),
        "overview": await asyncio.to_thread(overview),
    }
