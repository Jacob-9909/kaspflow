"""개인 원장. 뉴욕 현지 시각으로 입력하며 기존 SQLite 모의 계좌에는 쓰지 않는다."""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, time
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import pandas as pd
from fastapi import APIRouter, HTTPException
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ConfigDict, Field

router = APIRouter()
NY = ZoneInfo("America/New_York")
log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.desk_entry (
  id bigserial PRIMARY KEY, request_id uuid UNIQUE, event jsonb NOT NULL,
  reverses bigint UNIQUE REFERENCES stock.desk_entry, ordinal bigint,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS stock.desk_account (
  id bigserial PRIMARY KEY, symbol text NOT NULL, version text NOT NULL,
  capital numeric NOT NULL CHECK (capital > 0), started timestamptz NOT NULL DEFAULT now(),
  warning text, UNIQUE (symbol, version)
);
CREATE TABLE IF NOT EXISTS stock.desk_mark (
  account bigint REFERENCES stock.desk_account, day date, state jsonb NOT NULL,
  PRIMARY KEY (account, day)
);
"""


def configure(db_getter):
    global _db
    _db = db_getter


Symbol = Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9.-]{0,14}$")]
Amount = Annotated[Decimal, Field(ge=0, max_digits=20, decimal_places=8)]


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    key: UUID
    at: datetime
    kind: Literal["initial", "deposit", "withdraw", "buy", "sell", "skip", "thesis", "review"]
    symbol: Symbol | None = None
    replaces: int | None = Field(None, gt=0)
    version: str = Field("", max_length=120)
    qty: Amount = Decimal(0)
    core: Amount = Decimal(0)
    price: Amount = Decimal(0)
    fee: Amount = Decimal(0)
    source: Literal["manual", "signal"] = "manual"
    signal: str = Field("", max_length=160)
    note: str = Field("", max_length=3000)
    growth: str = Field("", max_length=1000)
    value: str = Field("", max_length=500)
    invalidate: str = Field("", max_length=1000)
    reference: str = Field("", max_length=1000)


def _check(ok, reason):
    if not ok:
        raise HTTPException(422, reason)


def _entry(row):
    return Entry.model_validate({k: v for k, v in row["event"].items() if k != "plan"})


def _balance(rows):
    cash = realized = Decimal(0)
    lots = {}
    seen = set()
    for row in rows:
        e = _entry(row)
        if e.kind in ("deposit", "withdraw"):
            _check(e.price > 0 and not e.symbol, "입출금액을 확인해 주세요.")
            cash += e.price if e.kind == "deposit" else -e.price
            _check(cash >= 0, "출금 시점에 현금이 부족합니다.")
            continue
        _check(e.symbol, "종목을 선택해 주세요.")
        if e.source == "signal":
            _check(e.signal, "원 신호를 입력해 주세요.")
        if e.kind in ("skip", "review", "thesis"):
            _check(e.note, "기록 내용을 입력해 주세요.")
            continue
        _check(e.qty > 0 and e.price > 0, "수량과 가격은 양수여야 합니다.")
        if e.kind == "initial":
            _check(e.symbol not in seen, "초기 잔고는 종목의 첫 거래로 한 번만 입력할 수 있습니다.")
            _check(e.core <= e.qty and (e.core == e.qty or e.version) and not e.fee,
                   "장기 수량을 확인하고 나머지 수량의 전략을 선택해 주세요.")
            lots[e.symbol, ""] = e.core, e.core * e.price
            if e.qty > e.core:
                lots[e.symbol, e.version] = e.qty - e.core, (e.qty - e.core) * e.price
        else:
            size, cost = lots.get((e.symbol, e.version), (0, 0))
            total = e.qty * e.price
            if e.kind == "buy":
                cash -= total + e.fee
                lots[e.symbol, e.version] = size + e.qty, cost + total + e.fee
            else:
                _check(e.qty <= size, "해당 보유분의 수량이 부족합니다.")
                basis = cost if size == e.qty else cost * e.qty / size
                cash += total - e.fee
                row["pnl"] = total - e.fee - basis
                realized += row["pnl"]
                lots[e.symbol, e.version] = size - e.qty, cost - basis
            _check(cash >= 0, "체결 시점에 현금이 부족합니다. 입금 기록을 확인해 주세요.")
        seen.add(e.symbol)
    holdings = {}
    for (symbol, version), (size, cost) in lots.items():
        if size:
            h = holdings.setdefault(symbol, dict(symbol=symbol, core=0, active=0, strategies={}, cost=0))
            h["cost"] += cost
            h["active" if version else "core"] += size
            if version:
                h["strategies"][version] = size
    for h in holdings.values():
        h["avg"] = h["cost"] / (h["active"] + h["core"])
    return dict(cash=cash, realized=realized, positions=list(holdings.values()))


def _rows(c):
    rows = c.execute("""SELECT e.id,e.event FROM stock.desk_entry e
        WHERE e.reverses IS NULL AND NOT EXISTS (SELECT FROM stock.desk_entry r WHERE r.reverses=e.id)
        ORDER BY (e.event->>'at')::timestamp, COALESCE(e.ordinal,e.id)""")
    return [dict(id=i, event=event) for i, event in rows]


def positions(db):
    with db.pool.connection() as c:
        return _balance(_rows(c))["positions"]


def symbols(db):
    with db.pool.connection() as c:
        paper = {s for s, in c.execute("SELECT DISTINCT symbol FROM stock.desk_account")}
    return sorted(paper | {p["symbol"] for p in positions(db)})


@router.post("/ledger")
def record(e: Entry):
    import research
    db = _db()
    _check(e.at.tzinfo is None and e.at <= datetime.now(NY).replace(tzinfo=None), "뉴욕 현지 시각을 확인해 주세요.")
    if e.version:
        _check(any(s["id"] == e.version for s in research.catalog(db)), "알 수 없는 전략입니다.")
    _check(not e.fee or e.kind in ("buy", "sell"), "체결에만 비용을 입력할 수 있습니다.")
    _check(not e.core or e.kind == "initial", "초기 잔고에만 장기 수량을 입력할 수 있습니다.")
    event = e.model_dump(mode="json")
    with db.pool.connection() as c, c.transaction():
        c.execute("LOCK TABLE stock.desk_entry IN SHARE ROW EXCLUSIVE MODE")
        same = c.execute("SELECT id,event FROM stock.desk_entry WHERE request_id=%s", (e.key,)).fetchone()
        if same:
            _check({k: same[1][k] for k in event} == event, "같은 요청 번호로 다른 기록을 저장할 수 없습니다.")
            return {"id": same[0]}
        ordinal = None
        if e.replaces:
            old = c.execute("""SELECT COALESCE(ordinal,id),event FROM stock.desk_entry
                WHERE id=%s AND reverses IS NULL AND NOT EXISTS
                (SELECT FROM stock.desk_entry WHERE reverses=%s)""", (e.replaces, e.replaces)).fetchone()
            _check(old, "이미 정정됐거나 존재하지 않는 기록입니다.")
            ordinal, original = old
            c.execute("INSERT INTO stock.desk_entry (event,reverses) VALUES (%s,%s)", (Jsonb(original), e.replaces))
            if original["symbol"] == e.symbol:
                event["plan"] = original.get("plan")
        if e.symbol and "plan" not in event:
            plan = c.execute("""SELECT price,version,stop,target FROM stock.desk_plan WHERE symbol=%s
                AND updated_at <= %s AT TIME ZONE 'America/New_York'""", (e.symbol, e.at)).fetchone()
            event["plan"] = dict(price=plan[0], version=plan[1], stop=plan[2], target=plan[3]) if plan else None
        i, = c.execute("""INSERT INTO stock.desk_entry (request_id,event,ordinal) VALUES (%s,%s,%s)
                         RETURNING id""", (e.key, Jsonb(event), ordinal)).fetchone()
        _balance(_rows(c))
        return {"id": i}


@router.get("/ledger")
def ledger():
    import research
    import scanner
    db = _db()
    with db.pool.connection() as c:
        rows = _rows(c)
    result = _balance(rows)
    for h in result["positions"]:
        try:
            df = scanner.history(db, h["symbol"])
        except Exception:
            log.exception("보유 시세 조회 실패")
            continue
        if df is not None and not df.empty:
            h["day"] = df.index[-1].date()
            h["close"] = float(df.Close.iloc[-1])
            h["unrealized"] = Decimal(str(h["close"])) * (h["core"] + h["active"]) - h["cost"]
    comparisons = []
    with db.pool.connection() as c:
        marks = c.execute("""SELECT a.symbol,a.version,a.capital,a.started,m.day,m.state
            FROM stock.desk_account a JOIN LATERAL
            (SELECT day,state FROM stock.desk_mark WHERE account=a.id ORDER BY day DESC LIMIT 1) m ON true
            WHERE m.state->>'hold' IS NOT NULL ORDER BY a.id DESC""").fetchall()
    for symbol, version, capital, start, last, state in marks:
        close_at = scanner.CALENDAR.session_close(last).astimezone(NY).to_pydatetime().replace(tzinfo=None)
        start = start.astimezone(NY).replace(tzinfo=None)
        actual, reason = _actual(rows, symbol, version, capital, start, close_at, Decimal(state["close"]))
        comparisons.append(dict(symbol=symbol, version=version, start=start.date(), end=last, actual=actual,
                                reason=reason, paper=Decimal(state["equity"]) - capital,
                                hold=Decimal(state["benchmark"]) - capital))
    return dict(**result, entries=rows[::-1], strategies=research.catalog(db), comparisons=comparisons)


def _actual(rows, symbol, version, capital, start, end, close):
    """같은 원금으로 재현할 수 있는 실제 체결만 비교한다."""
    qty = cashflow = Decimal(0)
    recorded = False
    for row in rows:
        if row["event"]["symbol"] != symbol or row["event"]["version"] != version:
            continue
        e = _entry(row)
        if e.at > end:
            break
        if e.kind == "initial":
            if e.at >= start and e.qty > e.core:
                return None, "기간 중 초기 잔고 입력"
            qty += e.qty - e.core
        elif e.kind in ("buy", "sell", "skip"):
            delta = e.qty if e.kind == "buy" else -e.qty if e.kind == "sell" else 0
            if e.at >= start:
                if not recorded and qty:
                    return None, "등록 전 보유분 있음"
                recorded = True
                cashflow -= delta * e.price + e.fee
                if capital + cashflow < 0:
                    return None, "모의 원금 초과"
            qty += delta
    if not recorded:
        return None, "실전 기록 없음"
    return cashflow + qty * close, None


class Account(BaseModel):
    symbol: Symbol
    version: str = Field(min_length=1, max_length=120)
    capital: Amount


def _eligible(db):
    import research
    verified = research.verified(db)
    return [s for s in research.catalog(db) if s["kind"] == "position" and s["id"] in verified]


@router.post("/accounts")
def register(a: Account):
    db = _db()
    _check(a.capital > 0 and any(s["id"] == a.version for s in _eligible(db)),
           "원금과 검증된 일봉 전략을 선택해 주세요.")
    with db.pool.connection() as c:
        row = c.execute("""INSERT INTO stock.desk_account(symbol,version,capital) VALUES (%s,%s,%s)
            ON CONFLICT DO NOTHING RETURNING id""", (a.symbol, a.version, a.capital)).fetchone()
        if not row:
            raise HTTPException(409, "이미 등록된 종목과 전략입니다.")
    return {"id": row[0]}


def _marks(df, targets, started, capital, previous=None):
    """누락된 날만 순서대로 복구한다. 이전에 확정한 신호는 시세 수정 후에도 유지한다."""
    cash, qty, hold, target, signal_day = capital, 0, None, None, None
    residual = capital
    bp = Decimal("0.0005")
    if previous:
        signal_day, state = previous
        cash, qty, hold, target = Decimal(state["cash"]), state["qty"], state["hold"], state["target"]
        residual = Decimal(state["residual"])
    divs = df["Dividends"].tolist() if "Dividends" in df else [0.0] * len(df)
    splits = df["Stock Splits"].tolist() if "Stock Splits" in df else [0.0] * len(df)
    for d, raw, close, want, div_val, split_val in zip(df.index, df.Open, df.Close, targets, divs, splits, strict=True):
        day = d.date()
        if signal_day and day <= signal_day:
            continue
        price = Decimal(str(raw))
        end = Decimal(str(close))
        if not all(x.is_finite() and x > 0 for x in (price, end)):
            raise ValueError("일봉 가격 오류")
        if split_val and pd.notna(split_val) and float(split_val) > 0:
            ratio = Decimal(str(split_val))
            if qty > 0:
                exact = Decimal(qty) * ratio
                qty = int(exact)
                cash += (exact - qty) * price
            if hold:
                exact_h = Decimal(hold) * ratio
                hold = int(exact_h)
                residual += (exact_h - hold) * price
        if div_val and pd.notna(div_val) and float(div_val) > 0:
            div_d = Decimal(str(div_val))
            if qty > 0:
                cash += Decimal(qty) * div_d
            if hold:
                residual += Decimal(hold) * div_d
        action, count, fee, fill = None, 0, Decimal(0), None
        if datetime.combine(day, time(9, 30), NY) > started and signal_day:
            if hold is None:
                hold = int(capital // (price * (1 + bp) ** 2))
                residual = capital - hold * price * (1 + bp) ** 2
            if target == 1 and not qty:
                fill = price * (1 + bp)
                count = int(cash // (fill * (1 + bp)))
                fee = count * fill * bp
                cash -= count * fill + fee
                qty = count
                action = "buy" if count else "skip"
            elif target == 0 and qty:
                fill = price * (1 - bp)
                count = qty
                fee = qty * fill * bp
                cash += qty * fill - fee
                qty, action = 0, "sell"
        target = None if pd.isna(want) else int(want)
        if day >= started.astimezone(NY).date() or day == df.index[-1].date():
            yield day, dict(cash=str(cash), qty=qty, equity=str(cash + end * qty), close=str(end),
                            hold=hold, residual=str(residual), benchmark=str(residual + (hold or 0) * end),
                            action=action, count=count, fee=str(fee), open=str(price),
                            fill=str(fill) if fill else None, target=target,
                            signal_day=signal_day.isoformat() if signal_day else None)
        signal_day = day


def settle(db):
    import research
    import scanner
    with db.pool.connection() as c:
        accounts = c.execute("""SELECT a.id,a.symbol,a.version,a.started,a.capital,m.day,m.state
          FROM stock.desk_account a LEFT JOIN LATERAL
          (SELECT day,state FROM stock.desk_mark WHERE account=a.id ORDER BY day DESC LIMIT 1) m ON true""").fetchall()
    for i, symbol, version, started, capital, day, state in accounts:
        try:
            last = scanner.last_session()
            if day == last:
                continue
            df_sig = scanner.history(db, symbol)
            df = scanner.history(db, symbol, adjusted=False)
            if df_sig is None or df_sig.empty or df_sig.index[-1].date() != last:
                raise ValueError("최신 확정 일봉 대기 중")
            if df is None or df.empty or df.index[-1].date() != last:
                raise ValueError("최신 확정 일봉 대기 중")
            start = day or min(started.astimezone(NY).date(), last)
            if not day:
                start = scanner.CALENDAR.date_to_session(start, direction="previous")
                if start.date() == started.astimezone(NY).date():
                    start = scanner.CALENDAR.previous_session(start)
            sessions = scanner.CALENDAR.sessions_in_range(start, last)
            if not sessions.isin(df.index).all() or not sessions.isin(df_sig.index).all():
                raise ValueError("일봉 누락으로 정산 보류")
            if state and abs(float(df.loc[str(day), "Close"]) / float(state["close"]) - 1) > 1e-6:
                raise ValueError("이전 종가 수정으로 정산 보류")
            raw_targets = research.signal(db, version, df_sig, symbol=symbol)
            targets = raw_targets.reindex(df.index) if isinstance(raw_targets, pd.Series) else raw_targets
            marks = list(_marks(df, targets, started, capital, (day, state) if day else None))
            with db.pool.connection() as c, c.transaction():
                for session, mark in marks:
                    c.execute("""INSERT INTO stock.desk_mark VALUES (%s,%s,%s)
                        ON CONFLICT DO NOTHING""", (i, session, Jsonb(mark)))
                warning = "최신 재무 자료 부족으로 다음 체결 보류" if marks and marks[-1][1]["target"] is None else None
                c.execute("UPDATE stock.desk_account SET warning=%s WHERE id=%s", (warning, i))
        except Exception as exc:
            if isinstance(exc, ValueError):
                warning = str(exc)
                log.warning("모의 계좌 %s: %s", i, warning)
            else:
                warning = "정산 오류로 보류"
                log.exception("모의 계좌 %s 정산 보류", i)
            with db.pool.connection() as c:
                c.execute("UPDATE stock.desk_account SET warning=%s WHERE id=%s", (warning, i))


async def loop():
    while True:
        try:
            await asyncio.to_thread(settle, _db())
        except Exception:
            log.exception("모의 정산 재시도 대기")
        await asyncio.sleep(300)


@router.get("/accounts")
def accounts():
    db = _db()
    with db.pool.connection() as c:
        rows = c.execute("""SELECT a.id,a.symbol,a.version,a.capital,a.started,a.warning,m.day,m.state,
                (SELECT count(*) FROM stock.desk_mark WHERE account=a.id AND state->>'action' IN ('buy','sell'))
            FROM stock.desk_account a LEFT JOIN LATERAL
            (SELECT day,state FROM stock.desk_mark WHERE account=a.id ORDER BY day DESC LIMIT 1) m ON true
            ORDER BY a.id DESC""").fetchall()
        fills = c.execute("""SELECT account,day,state FROM stock.desk_mark
            WHERE state->>'action' IS NOT NULL ORDER BY day DESC,account""").fetchall()
    return dict(strategies=_eligible(db), accounts=[
        dict(id=i, symbol=s, version=v, capital=float(cap), started=started.astimezone(NY).date(),
             warning=w, day=d, state=m, trades=t) for i, s, v, cap, started, w, d, m, t in rows],
        fills=[dict(id=i, day=d, **m) for i, d, m in fills])
