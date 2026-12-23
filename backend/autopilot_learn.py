"""완전 자동매매(Autopilot) 점진적 학습·전략 개선 계층.

A. AI 복기·교훈 메모리 (Playbook)
   - ai_hybrid_leader 의 과거 진입 심의·개장 게이트 판정(approve/caution/veto)을
     엄격히 인과적인 5거래일·20거래일 사후 수익률과 청산 거래 결과로 채점한다.
   - 표본·주기 조건을 만족하면 GPT-5.4-mini 가 최대 8개의 구조화된 운용 교훈을
     새 버전(stock.autopilot_ai_playbook)으로 요약하고 이후 심의 프롬프트에 주입한다.

B. 계량 봇 OOS 검증 기반 파라미터 개선 제안
   - 순수 계량 봇(use_ai=false)이 실전 20거래일 이상 축적되면(수동 실행 시 즉시)
     손절·익절·트레일링·타임스톱 제한 범위 안의 후보 설정을 백테스트(3년, 후반 1년 OOS)로 비교한다.
   - OOS 수익률·샤프 개선 및 MDD 악화 제한 게이트를 통과한 최선안만 pending 제안으로 저장하고,
     대시보드에서 승인 적용 · 기각 · 원복을 지원한다.
"""
from __future__ import annotations

import gc
import logging
import math
from datetime import date, datetime, timezone
from typing import Any, Literal

import pandas as pd
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict

log = logging.getLogger("kaspflow.autopilot_learn")

SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.autopilot_ai_playbook (
    version bigserial PRIMARY KEY,
    bot_key text NOT NULL,
    as_of date NOT NULL,
    sample_closed integer NOT NULL DEFAULT 0,
    sample_decisions integer NOT NULL DEFAULT 0,
    summary text NOT NULL,
    lessons jsonb NOT NULL,
    scorecard jsonb NOT NULL,
    model text NOT NULL,
    tokens integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_autopilot_ai_playbook_bot_ver
    ON stock.autopilot_ai_playbook (bot_key, version DESC);

CREATE TABLE IF NOT EXISTS stock.autopilot_param_proposal (
    id bigserial PRIMARY KEY,
    bot_id bigint NOT NULL REFERENCES stock.autopilot_bot(id) ON DELETE CASCADE,
    bot_key text NOT NULL,
    as_of date NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'applied', 'rejected', 'rolled_back', 'superseded')),
    base_config jsonb NOT NULL,
    proposed_config jsonb NOT NULL,
    diff jsonb NOT NULL,
    base_metrics jsonb NOT NULL,
    proposed_metrics jsonb NOT NULL,
    rationale text NOT NULL,
    live_days integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    decided_at timestamptz
);
CREATE INDEX IF NOT EXISTS idx_autopilot_param_proposal_bot_time
    ON stock.autopilot_param_proposal (bot_id, created_at DESC);
"""

AI_BOT_KEY = "ai_hybrid_leader"
PORTFOLIO_SYMBOL = "__PORTFOLIO__"

# 안전 게이트
PLAYBOOK_MIN_CLOSED = 3
PLAYBOOK_MIN_SCORED = 5
PLAYBOOK_EVERY_DAYS = 7
PLAYBOOK_MIN_NEW_SCORED = 3
MAX_LESSONS = 8

PROPOSAL_MIN_LIVE_DAYS = 20
PROPOSAL_EVERY_DAYS = 7
PROPOSAL_MIN_TRADES = 20
PROPOSAL_MIN_SHARPE_GAIN = 0.08
PROPOSAL_MIN_OOS_GAIN = 0.015
PROPOSAL_MAX_MDD_WORSE = 0.01

PARAM_BOUNDS: dict[str, tuple[float, float]] = {
    "sl_atr_mult": (1.5, 4.0),
    "sl_hard_pct": (4.0, 14.0),
    "tp_atr_mult": (2.5, 8.0),
    "tp_hard_pct": (10.0, 40.0),
    "trail_activate_pct": (3.0, 14.0),
    "trail_atr_mult": (1.4, 3.5),
    "time_stop_days": (10, 90),
}

PLAYBOOK_SYSTEM = (
    "너는 미국 주식 AI 자동매매 데스크의 전략 복기 담당자다. "
    "제공된 사후 채점표(scorecard: 승인·주의·거부 판정별 5일·20일 평균 수익률, 거부 방어율, 청산 사유별 성과, "
    "최고·최저 거래)와 이전 교훈(previous_playbook)만 근거로 다음 운용에 반영할 실무 교훈을 정리한다. "
    "없는 수치나 사건을 만들지 말고, 표본이 작으면 confidence='low'로 보수적으로 판정한다. "
    "lessons는 최대 8개, 각 rule은 구체적이고 관찰 가능한 한국어 한 문장으로 작성한다. "
    "evidence에는 이를 뒷받침하는 실제 수치를 짧게 인용한다."
)


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PlaybookLesson(_StrictModel):
    category: Literal["entry_filter", "risk_exit", "regime", "sector", "sizing"]
    rule: str
    evidence: str
    confidence: Literal["low", "medium", "high"]


class PlaybookUpdate(_StrictModel):
    summary: str
    lessons: list[PlaybookLesson]


def _f(val, digits: int = 6) -> float | None:
    if val is None:
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return round(v, digits) if math.isfinite(v) else None


def _avg(vals: list[float]) -> float | None:
    return _f(sum(vals) / len(vals), 6) if vals else None


def _hit(vals: list[float], *, negative: bool = False) -> float | None:
    if not vals:
        return None
    hits = sum(1 for v in vals if (v < 0 if negative else v > 0))
    return _f(hits / len(vals), 4)


def _canonical_decision(kind: str, decision: str) -> str | None:
    if kind == "entry_review":
        if decision in ("approve", "caution", "veto"):
            return decision
        return None
    if kind.startswith("intraday_open:"):
        if decision == "execute":
            return "approve"
        if decision == "caution":
            return "caution"
        if decision == "cancel":
            return "veto"
    return None


def _forward_return(df: pd.DataFrame | None, session_day: date, sessions_ahead: int) -> float | None:
    """session_day 기준 정확히 N거래일 뒤 종가 수익률(엄격히 인과적). 표본이 부족하면 None."""
    if df is None or df.empty or sessions_ahead <= 0 or "Close" not in df.columns:
        return None
    idx = df.index
    try:
        if hasattr(idx, "date"):
            dates = [d.date() if hasattr(d, "date") else d for d in idx]
        else:
            dates = [date.fromisoformat(str(d)[:10]) for d in idx]
    except Exception:
        return None
    # session_day 이상인 첫 거래일을 기준으로 삼는다.
    pos = None
    for i, d in enumerate(dates):
        if d >= session_day:
            pos = i
            break
    if pos is None or pos + sessions_ahead >= len(dates):
        return None
    try:
        p0 = float(df["Close"].iloc[pos])
        p1 = float(df["Close"].iloc[pos + sessions_ahead])
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(p0) and math.isfinite(p1) and p0 > 0 and p1 > 0):
        return None
    return _f(p1 / p0 - 1.0, 6)


def _load_cached_frame(db, symbol: str, cache: dict[str, pd.DataFrame | None]) -> pd.DataFrame | None:
    if symbol in cache:
        return cache[symbol]
    import market
    data = db.get("desk:daily:" + symbol, 30 * 86400)
    if data:
        df = market.frame(data)
        if not df.empty:
            cache[symbol] = df.sort_index()
            return cache[symbol]
    cache[symbol] = None
    return None


def evaluate_ai_scorecard(
    db,
    bot_key: str = AI_BOT_KEY,
    frames: dict[str, pd.DataFrame] | None = None,
    *,
    as_of: date | None = None,
) -> dict[str, Any]:
    """AI 진입 심의·개장 게이트 판정의 사후 5일·20일 수익률 및 청산 거래 성과 집계(읽기 전용)."""
    today = as_of or datetime.now(timezone.utc).date()
    frame_cache: dict[str, pd.DataFrame | None] = dict(frames) if frames else {}

    with db.pool.connection() as c:
        dec_rows = c.execute(
            """SELECT session_day, symbol, kind, decision, conviction, payload
            FROM stock.autopilot_ai_decision
            WHERE bot_key=%s
              AND symbol <> %s
              AND (kind = 'entry_review' OR kind LIKE 'intraday_open:%%')
            ORDER BY session_day DESC, id DESC LIMIT 200""",
            (bot_key, PORTFOLIO_SYMBOL),
        ).fetchall()
        sell_rows = c.execute(
            """SELECT o.fill_day, o.symbol, o.exit_kind, o.pnl, o.pnl_pct, o.reason
            FROM stock.autopilot_order o
            JOIN stock.autopilot_bot b ON b.id = o.bot_id
            WHERE b.key=%s AND o.side='sell' AND o.status='filled'
            ORDER BY o.fill_day DESC, o.id DESC LIMIT 200""",
            (bot_key,),
        ).fetchall()

    buckets: dict[str, dict[str, Any]] = {
        k: {"n": 0, "r5": [], "r20": []} for k in ("approve", "caution", "veto")
    }
    evaluated: list[dict[str, Any]] = []
    scored_5d_total = 0
    scored_20d_total = 0

    for row in dec_rows:
        s_day, symbol, kind, decision, conviction, payload = row
        canon = _canonical_decision(kind, decision)
        if canon is None:
            continue
        day_obj = s_day if isinstance(s_day, date) else date.fromisoformat(str(s_day)[:10])
        df = _load_cached_frame(db, symbol, frame_cache)
        r5 = _forward_return(df, day_obj, 5)
        r20 = _forward_return(df, day_obj, 20)
        b = buckets[canon]
        b["n"] += 1
        if r5 is not None:
            b["r5"].append(r5)
            scored_5d_total += 1
        if r20 is not None:
            b["r20"].append(r20)
            scored_20d_total += 1
        if len(evaluated) < 25:
            p = payload if isinstance(payload, dict) else {}
            evaluated.append({
                "day": day_obj.isoformat(),
                "symbol": symbol,
                "kind": kind,
                "decision": decision,
                "bucket": canon,
                "conviction": _f(conviction, 3),
                "ret_5d": r5,
                "ret_20d": r20,
                "reason": str(p.get("thesis") or p.get("reason") or "")[:160],
            })

    by_decision: dict[str, dict[str, Any]] = {}
    for k, b in buckets.items():
        by_decision[k] = {
            "n": b["n"],
            "scored_5d": len(b["r5"]),
            "avg_5d": _avg(b["r5"]),
            "hit_5d": _hit(b["r5"], negative=(k == "veto")),
            "scored_20d": len(b["r20"]),
            "avg_20d": _avg(b["r20"]),
            "hit_20d": _hit(b["r20"], negative=(k == "veto")),
        }

    veto_saved_rate_5d = by_decision["veto"]["hit_5d"]
    app_5 = by_decision["approve"]["avg_5d"]
    veto_5 = by_decision["veto"]["avg_5d"]
    approve_vs_veto_spread_5d = _f(app_5 - veto_5, 6) if (app_5 is not None and veto_5 is not None) else None

    # 청산 거래 성과 집계
    trade_items: list[dict[str, Any]] = []
    exit_groups: dict[str, list[float]] = {}
    all_rets: list[float] = []
    wins = 0
    for r in sell_rows:
        f_day, sym, exit_kind, pnl, pnl_pct, reason = r
        ek = exit_kind or "signal"
        ret = float(pnl_pct) if pnl_pct is not None else 0.0
        if pnl is not None and float(pnl) > 0:
            wins += 1
        elif pnl is None and ret > 0:
            wins += 1
        all_rets.append(ret)
        exit_groups.setdefault(ek, []).append(ret)
        trade_items.append({
            "fill_day": f_day.isoformat() if hasattr(f_day, "isoformat") else str(f_day),
            "symbol": sym,
            "exit_kind": ek,
            "pnl": _f(pnl, 2),
            "pnl_pct": _f(ret, 6),
            "reason": str(reason or "")[:120],
        })

    by_exit_kind = {
        k: {"n": len(vs), "avg_ret": _avg(vs), "win_rate": _hit(vs)}
        for k, vs in sorted(exit_groups.items())
    }
    ranked_trades = sorted(trade_items, key=lambda t: t["pnl_pct"] if t["pnl_pct"] is not None else 0.0, reverse=True)
    closed_trades = len(trade_items)

    return {
        "as_of": today.isoformat(),
        "bot_key": bot_key,
        "total_decisions": sum(b["n"] for b in buckets.values()),
        "scored_5d_total": scored_5d_total,
        "scored_20d_total": scored_20d_total,
        "by_decision": by_decision,
        "veto_saved_rate_5d": veto_saved_rate_5d,
        "approve_vs_veto_spread_5d": approve_vs_veto_spread_5d,
        "closed_trades": closed_trades,
        "live_win_rate": _f(wins / closed_trades, 4) if closed_trades else None,
        "live_avg_ret": _avg(all_rets),
        "by_exit_kind": by_exit_kind,
        "best_trades": ranked_trades[:5],
        "worst_trades": list(reversed(ranked_trades[-5:])) if closed_trades else [],
        "recent_evaluated": evaluated,
        "ready_for_playbook": bool(closed_trades >= PLAYBOOK_MIN_CLOSED or scored_5d_total >= PLAYBOOK_MIN_SCORED),
    }


def _playbook_row(row) -> dict[str, Any]:
    return {
        "version": int(row[0]),
        "bot_key": row[1],
        "as_of": row[2].isoformat() if hasattr(row[2], "isoformat") else str(row[2]),
        "sample_closed": int(row[3]),
        "sample_decisions": int(row[4]),
        "summary": row[5],
        "lessons": row[6] if isinstance(row[6], list) else [],
        "scorecard": row[7] if isinstance(row[7], dict) else {},
        "model": row[8],
        "tokens": int(row[9]),
        "created_at": row[10].isoformat() if hasattr(row[10], "isoformat") else str(row[10]),
    }


def get_latest_playbook(db, bot_key: str = AI_BOT_KEY) -> dict[str, Any] | None:
    try:
        with db.pool.connection() as c:
            row = c.execute(
                """SELECT version, bot_key, as_of, sample_closed, sample_decisions, summary, lessons, scorecard, model, tokens, created_at
                FROM stock.autopilot_ai_playbook
                WHERE bot_key=%s ORDER BY version DESC LIMIT 1""",
                (bot_key,),
            ).fetchone()
    except Exception:
        log.warning("운용 교훈 조회 실패: %s", bot_key)
        return None
    return _playbook_row(row) if row else None


def get_playbook_history(db, bot_key: str = AI_BOT_KEY, limit: int = 10) -> list[dict[str, Any]]:
    with db.pool.connection() as c:
        rows = c.execute(
            """SELECT version, bot_key, as_of, sample_closed, sample_decisions, summary, lessons, scorecard, model, tokens, created_at
            FROM stock.autopilot_ai_playbook
            WHERE bot_key=%s ORDER BY version DESC LIMIT %s""",
            (bot_key, limit),
        ).fetchall()
    return [_playbook_row(r) for r in rows]


def refresh_ai_playbook(
    db,
    bot_key: str = AI_BOT_KEY,
    *,
    frames: dict[str, pd.DataFrame] | None = None,
    as_of: date | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """사후 채점표를 바탕으로 AI 운용 교훈(Playbook)을 새 버전으로 갱신한다."""
    import autopilot_ai

    scorecard = evaluate_ai_scorecard(db, bot_key, frames, as_of=as_of)
    closed = scorecard["closed_trades"]
    scored = scorecard["scored_5d_total"]

    if force:
        if closed < 1 and scored < 1:
            return {"updated": False, "reason": "채점된 AI 판단이나 청산 거래가 아직 없습니다.", "scorecard": scorecard}
    else:
        if not scorecard["ready_for_playbook"]:
            return {
                "updated": False,
                "reason": f"표본 부족 (청산 {closed}/{PLAYBOOK_MIN_CLOSED}, 5일 채점 {scored}/{PLAYBOOK_MIN_SCORED})",
                "scorecard": scorecard,
            }

    prev = get_latest_playbook(db, bot_key)
    if not force and prev:
        try:
            created = datetime.fromisoformat(prev["created_at"])
            if created.tzinfo is None:
                created = created.replace(tzinfo=timezone.utc)
            age_days = (datetime.now(timezone.utc) - created).total_seconds() / 86400
        except ValueError:
            age_days = PLAYBOOK_EVERY_DAYS
        new_closed = closed - prev["sample_closed"]
        new_scored = scored - prev["sample_decisions"]
        if age_days < PLAYBOOK_EVERY_DAYS:
            return {"updated": False, "reason": f"갱신 주기 대기 중 ({age_days:.1f}/{PLAYBOOK_EVERY_DAYS}일)", "scorecard": scorecard}
        if new_closed <= 0 and new_scored < PLAYBOOK_MIN_NEW_SCORED:
            return {"updated": False, "reason": "새로 축적된 청산/채점 표본이 부족합니다.", "scorecard": scorecard}

    client = autopilot_ai.OpenAIAutoClient.from_env()
    if not client.enabled:
        return {"updated": False, "reason": "OPENAI_API_KEY 미설정", "scorecard": scorecard}

    payload = {
        "as_of": scorecard["as_of"],
        "bot_key": bot_key,
        "scorecard": {
            k: scorecard[k] for k in (
                "total_decisions", "scored_5d_total", "scored_20d_total", "by_decision",
                "veto_saved_rate_5d", "approve_vs_veto_spread_5d",
                "closed_trades", "live_win_rate", "live_avg_ret",
                "by_exit_kind", "best_trades", "worst_trades",
            )
        },
        "previous_playbook": (
            {"version": prev["version"], "summary": prev["summary"], "lessons": prev["lessons"]}
            if prev else None
        ),
    }
    parsed, tokens = client.generate(
        db, "playbook_review", PLAYBOOK_SYSTEM, payload, PlaybookUpdate, max_completion_tokens=2000,
    )
    lessons = [
        {
            "category": l.category,
            "rule": str(l.rule).strip()[:240],
            "evidence": str(l.evidence).strip()[:200],
            "confidence": l.confidence,
        }
        for l in parsed.lessons[:MAX_LESSONS]
        if str(l.rule).strip()
    ]
    summary = str(parsed.summary).strip()[:400]
    day_val = date.fromisoformat(scorecard["as_of"])
    with db.pool.connection() as c:
        row = c.execute(
            """INSERT INTO stock.autopilot_ai_playbook
                (bot_key, as_of, sample_closed, sample_decisions, summary, lessons, scorecard, model, tokens)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
            RETURNING version, bot_key, as_of, sample_closed, sample_decisions, summary, lessons, scorecard, model, tokens, created_at""",
            (
                bot_key, day_val, closed, scored, summary,
                Jsonb(lessons), Jsonb(payload["scorecard"]), client.model, int(tokens),
            ),
        ).fetchone()
    return {"updated": True, "playbook": _playbook_row(row), "scorecard": scorecard}


# ------------------------------------------------------------
# B. 계량 봇 제한 범위 파라미터 후보 탐색 & OOS 검증 제안
# ------------------------------------------------------------

def _clamp_param(key: str, val: float) -> int | float:
    lo, hi = PARAM_BOUNDS[key]
    clamped = max(lo, min(hi, float(val)))
    if key == "time_stop_days":
        return int(round(clamped))
    return round(clamped, 2)


def generate_param_candidates(base_cfg: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """현재 설정 주변의 제한 범위 내 단일/짝 조정 후보 최대 8개를 만든다."""
    specs: list[tuple[str, dict[str, tuple[str, float]]]] = [
        ("손절 축소", {"sl_atr_mult": ("mul", 0.85), "sl_hard_pct": ("mul", 0.85)}),
        ("손절 여유 확대", {"sl_atr_mult": ("mul", 1.15), "sl_hard_pct": ("mul", 1.15)}),
        ("트레일링 조기 활성화", {"trail_activate_pct": ("mul", 0.80)}),
        ("트레일링 폭 타이트", {"trail_atr_mult": ("mul", 0.85)}),
        ("익절 목표 상향", {"tp_atr_mult": ("mul", 1.20), "tp_hard_pct": ("mul", 1.20)}),
        ("익절 목표 하향", {"tp_atr_mult": ("mul", 0.85), "tp_hard_pct": ("mul", 0.85)}),
        ("타임스톱 단축", {"time_stop_days": ("mul", 0.75)}),
        ("타임스톱 연장", {"time_stop_days": ("mul", 1.25)}),
    ]
    out: list[tuple[str, dict[str, Any]]] = []
    seen: set[tuple[tuple[str, Any], ...]] = set()
    base_sig = tuple(sorted((k, base_cfg.get(k)) for k in PARAM_BOUNDS))
    seen.add(base_sig)
    for label, changes in specs:
        cand = dict(base_cfg)
        changed = False
        for k, (op, factor) in changes.items():
            if k not in base_cfg or base_cfg[k] is None:
                continue
            cur = float(base_cfg[k])
            nxt = _clamp_param(k, cur * factor if op == "mul" else cur + factor)
            if nxt != base_cfg[k]:
                cand[k] = nxt
                changed = True
        if not changed:
            continue
        sig = tuple(sorted((k, cand.get(k)) for k in PARAM_BOUNDS))
        if sig in seen:
            continue
        seen.add(sig)
        out.append((label, cand))
    return out


def config_diff(base_cfg: dict[str, Any], prop_cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    diff: dict[str, dict[str, Any]] = {}
    for k in sorted(set(base_cfg) | set(prop_cfg)):
        if base_cfg.get(k) != prop_cfg.get(k):
            diff[k] = {"before": base_cfg.get(k), "after": prop_cfg.get(k)}
    return diff


def _pick_metrics(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        "ret": _f(summary.get("ret"), 6),
        "cagr": _f(summary.get("cagr"), 6),
        "sharpe": _f(summary.get("sharpe"), 4),
        "drawdown": _f(summary.get("drawdown"), 6),
        "oos_ret": _f(summary.get("oos_ret"), 6),
        "oos_excess": _f(summary.get("oos_excess"), 6),
        "win_rate": _f(summary.get("win_rate"), 4),
        "closed_trades": int(summary.get("closed_trades") or 0),
    }


def passes_proposal_gate(base_m: dict[str, Any], cand_m: dict[str, Any]) -> bool:
    """과적합 방지를 위한 엄격한 OOS·샤프·MDD 검증 게이트."""
    if int(cand_m.get("closed_trades") or 0) < PROPOSAL_MIN_TRADES:
        return False
    b_sh, c_sh = base_m.get("sharpe"), cand_m.get("sharpe")
    b_oos, c_oos = base_m.get("oos_ret"), cand_m.get("oos_ret")
    b_mdd, c_mdd = base_m.get("drawdown"), cand_m.get("drawdown")
    if None in (b_sh, c_sh, b_oos, c_oos, b_mdd, c_mdd):
        return False
    return (
        float(c_sh) >= float(b_sh) + PROPOSAL_MIN_SHARPE_GAIN
        and float(c_oos) >= float(b_oos) + PROPOSAL_MIN_OOS_GAIN
        and float(c_mdd) >= float(b_mdd) - PROPOSAL_MAX_MDD_WORSE
    )


def _proposal_row(row) -> dict[str, Any]:
    return {
        "id": int(row[0]),
        "bot_id": int(row[1]),
        "bot_key": row[2],
        "as_of": row[3].isoformat() if hasattr(row[3], "isoformat") else str(row[3]),
        "status": row[4],
        "base_config": row[5] if isinstance(row[5], dict) else {},
        "proposed_config": row[6] if isinstance(row[6], dict) else {},
        "diff": row[7] if isinstance(row[7], dict) else {},
        "base_metrics": row[8] if isinstance(row[8], dict) else {},
        "proposed_metrics": row[9] if isinstance(row[9], dict) else {},
        "rationale": row[10],
        "live_days": int(row[11]),
        "created_at": row[12].isoformat() if hasattr(row[12], "isoformat") else str(row[12]),
        "decided_at": row[13].isoformat() if row[13] else None,
    }


def list_proposals(db, limit: int = 30) -> list[dict[str, Any]]:
    with db.pool.connection() as c:
        rows = c.execute(
            """SELECT id, bot_id, bot_key, as_of, status, base_config, proposed_config, diff,
                      base_metrics, proposed_metrics, rationale, live_days, created_at, decided_at
            FROM stock.autopilot_param_proposal
            ORDER BY created_at DESC, id DESC LIMIT %s""",
            (limit,),
        ).fetchall()
    return [_proposal_row(r) for r in rows]


def evaluate_param_proposals(db, *, force: bool = False) -> dict[str, Any]:
    """순수 계량 봇에 대해 제한 범위 후보를 백테스트로 평가해 게이트 통과안만 제안으로 저장."""
    import autopilot as ap

    now = datetime.now(timezone.utc)
    today = now.date()
    eligible: list[tuple[dict[str, Any], int]] = []
    with db.pool.connection() as c:
        rows = c.execute(
            f"SELECT {ap._BOT_COLS} FROM stock.autopilot_bot WHERE status='active' ORDER BY id"
        ).fetchall()
        for r in rows:
            bot = ap._bot_row(r)
            if bot["config"].get("use_ai"):
                continue
            live_days = int(
                c.execute("SELECT count(*) FROM stock.autopilot_mark WHERE bot_id=%s", (bot["id"],)).fetchone()[0]
            )
            if not force:
                if live_days < PROPOSAL_MIN_LIVE_DAYS:
                    continue
                last_p = c.execute(
                    "SELECT created_at FROM stock.autopilot_param_proposal WHERE bot_id=%s ORDER BY created_at DESC LIMIT 1",
                    (bot["id"],),
                ).fetchone()
                if last_p and last_p[0] is not None:
                    age_days = (now - last_p[0]).total_seconds() / 86400
                    if age_days < PROPOSAL_EVERY_DAYS:
                        continue
            eligible.append((bot, live_days))

    if not eligible:
        return {"evaluated": 0, "created": 0, "skipped": True, "reason": "조건을 만족하는 계량 봇 없음"}

    sectors: dict[str, str] = {}
    frames: dict[str, pd.DataFrame] = {}
    feat_frames: dict[str, pd.DataFrame] = {}
    evaluated = 0
    created = 0
    try:
        sectors, frames = ap.load_universe(db, fetch_missing_core=False)
        spy_df = frames.get("SPY")
        if spy_df is None or spy_df.empty:
            return {"evaluated": 0, "created": 0, "skipped": True, "reason": "SPY 캐시 시세 없음"}
        qqq_df = frames.get("QQQ")
        spy_close = spy_df["Close"]
        ranked: list[tuple[float, str]] = []
        for sym, df in frames.items():
            if sym in ap.BENCHMARKS or sym in ap.DEFENSIVE_ETFS or len(df) < 220:
                continue
            dv = float((df["Close"] * df["Volume"]).tail(20).mean())
            if math.isfinite(dv) and dv >= ap.MIN_DOLLAR_VOL:
                ranked.append((dv, sym))
        ranked.sort(reverse=True)
        selected = [s for _, s in ranked[:ap.BACKTEST_MAX_SYMS]] + [s for s in ap.DEFENSIVE_ETFS if s in frames]
        feat_frames = {sym: ap.compute_features(frames[sym], spy_close) for sym in selected}

        for bot, live_days in eligible:
            evaluated += 1
            base_cfg = dict(bot["config"])
            base_summary, _ = ap.simulate_bot(
                bot["key"], base_cfg, feat_frames, sectors, spy_df, qqq_df,
                capital=bot["capital"], days_limit=ap.BACKTEST_DAYS,
            )
            base_m = _pick_metrics(base_summary)
            best: tuple[str, dict[str, Any], dict[str, Any]] | None = None
            for label, cand_cfg in generate_param_candidates(base_cfg):
                cand_summary, _ = ap.simulate_bot(
                    bot["key"], cand_cfg, feat_frames, sectors, spy_df, qqq_df,
                    capital=bot["capital"], days_limit=ap.BACKTEST_DAYS,
                )
                cand_m = _pick_metrics(cand_summary)
                if not passes_proposal_gate(base_m, cand_m):
                    continue
                if best is None:
                    best = (label, cand_cfg, cand_m)
                else:
                    cur_key = (float(cand_m["oos_ret"]), float(cand_m["sharpe"]))
                    best_key = (float(best[2]["oos_ret"]), float(best[2]["sharpe"]))
                    if cur_key > best_key:
                        best = (label, cand_cfg, cand_m)
            if best is None:
                continue
            label, prop_cfg, prop_m = best
            diff = config_diff(base_cfg, prop_cfg)
            if not diff:
                continue
            caveat = f" (주의: 실전 표본 {live_days}거래일로 권장 {PROPOSAL_MIN_LIVE_DAYS}거래일 미만)" if live_days < PROPOSAL_MIN_LIVE_DAYS else ""
            d_sh = float(prop_m["sharpe"]) - float(base_m["sharpe"])
            d_oos = (float(prop_m["oos_ret"]) - float(base_m["oos_ret"])) * 100
            d_mdd = (float(prop_m["drawdown"]) - float(base_m["drawdown"])) * 100
            rationale = (
                f"[{label}] 3년 백테스트 검증 통과: 샤프 {d_sh:+.2f}, 후반 1년 OOS {d_oos:+.1f}%p, "
                f"MDD {d_mdd:+.1f}%p (청산 {prop_m['closed_trades']}건){caveat}"
            )
            with db.pool.connection() as c, c.transaction():
                c.execute(
                    "UPDATE stock.autopilot_param_proposal SET status='superseded', decided_at=now() WHERE bot_id=%s AND status='pending'",
                    (bot["id"],),
                )
                c.execute(
                    """INSERT INTO stock.autopilot_param_proposal
                        (bot_id, bot_key, as_of, status, base_config, proposed_config, diff,
                         base_metrics, proposed_metrics, rationale, live_days)
                    VALUES (%s,%s,%s,'pending',%s,%s,%s,%s,%s,%s,%s)""",
                    (
                        bot["id"], bot["key"], today,
                        Jsonb(base_cfg), Jsonb(prop_cfg), Jsonb(diff),
                        Jsonb(base_m), Jsonb(prop_m), rationale, live_days,
                    ),
                )
            created += 1
    finally:
        feat_frames.clear()
        frames.clear()
        gc.collect()

    return {"evaluated": evaluated, "created": created, "skipped": False}


def apply_proposal(db, proposal_id: int) -> dict[str, Any]:
    with db.pool.connection() as c, c.transaction():
        row = c.execute(
            """SELECT id, bot_id, bot_key, as_of, status, base_config, proposed_config, diff,
                      base_metrics, proposed_metrics, rationale, live_days, created_at, decided_at
            FROM stock.autopilot_param_proposal WHERE id=%s FOR UPDATE""",
            (proposal_id,),
        ).fetchone()
        if not row:
            raise LookupError("개선 제안을 찾을 수 없습니다.")
        if row[4] != "pending":
            raise ValueError(f"검토 대기 중인 제안만 적용할 수 있습니다 (현재: {row[4]}).")
        c.execute(
            "UPDATE stock.autopilot_bot SET config=%s, backtest_updated_at=NULL, updated_at=now() WHERE id=%s",
            (Jsonb(row[6]), row[1]),
        )
        c.execute(
            "UPDATE stock.autopilot_param_proposal SET status='superseded', decided_at=now() WHERE bot_id=%s AND status='pending' AND id<>%s",
            (row[1], proposal_id),
        )
        updated = c.execute(
            """UPDATE stock.autopilot_param_proposal
            SET status='applied', decided_at=now()
            WHERE id=%s
            RETURNING id, bot_id, bot_key, as_of, status, base_config, proposed_config, diff,
                      base_metrics, proposed_metrics, rationale, live_days, created_at, decided_at""",
            (proposal_id,),
        ).fetchone()
    return _proposal_row(updated)


def reject_proposal(db, proposal_id: int) -> dict[str, Any]:
    with db.pool.connection() as c, c.transaction():
        row = c.execute(
            "SELECT status FROM stock.autopilot_param_proposal WHERE id=%s FOR UPDATE",
            (proposal_id,),
        ).fetchone()
        if not row:
            raise LookupError("개선 제안을 찾을 수 없습니다.")
        if row[0] != "pending":
            raise ValueError(f"검토 대기 중인 제안만 기각할 수 있습니다 (현재: {row[0]}).")
        updated = c.execute(
            """UPDATE stock.autopilot_param_proposal
            SET status='rejected', decided_at=now()
            WHERE id=%s
            RETURNING id, bot_id, bot_key, as_of, status, base_config, proposed_config, diff,
                      base_metrics, proposed_metrics, rationale, live_days, created_at, decided_at""",
            (proposal_id,),
        ).fetchone()
    return _proposal_row(updated)


def rollback_proposal(db, proposal_id: int) -> dict[str, Any]:
    with db.pool.connection() as c, c.transaction():
        row = c.execute(
            """SELECT id, bot_id, status, base_config
            FROM stock.autopilot_param_proposal WHERE id=%s FOR UPDATE""",
            (proposal_id,),
        ).fetchone()
        if not row:
            raise LookupError("개선 제안을 찾을 수 없습니다.")
        if row[2] != "applied":
            raise ValueError(f"적용된 제안만 되돌릴 수 있습니다 (현재: {row[2]}).")
        c.execute(
            "UPDATE stock.autopilot_bot SET config=%s, backtest_updated_at=NULL, updated_at=now() WHERE id=%s",
            (Jsonb(row[3]), row[1]),
        )
        updated = c.execute(
            """UPDATE stock.autopilot_param_proposal
            SET status='rolled_back', decided_at=now()
            WHERE id=%s
            RETURNING id, bot_id, bot_key, as_of, status, base_config, proposed_config, diff,
                      base_metrics, proposed_metrics, rationale, live_days, created_at, decided_at""",
            (proposal_id,),
        ).fetchone()
    return _proposal_row(updated)


def learning_overview(db, bot_key: str = AI_BOT_KEY) -> dict[str, Any]:
    """대시보드 '학습 · 전략 개선' 탭용 읽기 전용 현황."""
    scorecard = evaluate_ai_scorecard(db, bot_key)
    history = get_playbook_history(db, bot_key, limit=10)
    return {
        "ai_scorecard": scorecard,
        "active_playbook": history[0] if history else None,
        "playbook_history": history,
        "proposals": list_proposals(db, limit=30),
        "gates": {
            "playbook_min_closed": PLAYBOOK_MIN_CLOSED,
            "playbook_min_scored": PLAYBOOK_MIN_SCORED,
            "playbook_every_days": PLAYBOOK_EVERY_DAYS,
            "proposal_min_live_days": PROPOSAL_MIN_LIVE_DAYS,
            "proposal_every_days": PROPOSAL_EVERY_DAYS,
            "proposal_min_trades": PROPOSAL_MIN_TRADES,
            "proposal_min_sharpe_gain": PROPOSAL_MIN_SHARPE_GAIN,
            "proposal_min_oos_gain": PROPOSAL_MIN_OOS_GAIN,
            "proposal_max_mdd_worse": PROPOSAL_MAX_MDD_WORSE,
        },
    }


def run_scheduled_learning(db) -> dict[str, Any]:
    """백그라운드 루프에서 호출. 주기·표본 조건을 만족할 때만 복기와 제안 탐색을 실행한다."""
    out: dict[str, Any] = {}
    try:
        out["playbook"] = refresh_ai_playbook(db, AI_BOT_KEY, force=False)
    except Exception as exc:
        log.warning("AI 운용 교훈 자동 갱신 실패: %r", exc)
        out["playbook"] = {"updated": False, "reason": f"{type(exc).__name__}: {exc}"[:160]}
    try:
        out["proposals"] = evaluate_param_proposals(db, force=False)
    except Exception as exc:
        log.warning("계량 봇 파라미터 제안 탐색 실패: %r", exc)
        out["proposals"] = {"evaluated": 0, "created": 0, "reason": f"{type(exc).__name__}: {exc}"[:160]}
    return out
