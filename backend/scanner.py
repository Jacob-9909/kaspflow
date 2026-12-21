"""미국 정규장 마감 후 지수 검색 및 관심·보유·계획 가격 감시."""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import timedelta

import exchange_calendars
import httpx
import numpy as np
import pandas as pd
from bs4 import BeautifulSoup
from fastapi import APIRouter, HTTPException
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field

import market

router = APIRouter()
log = logging.getLogger("kaspflow.scanner")
CALENDAR = exchange_calendars.get_calendar("XNYS")
NY = "America/New_York"
STEP = pd.Timedelta(minutes=5)
OHLCV = ["Open", "High", "Low", "Close", "Volume"]
RAW_COLS = [*OHLCV, "Dividends", "Stock Splits"]
SOURCE = "Yahoo Finance · yfinance 5m"
SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.desk_scan (
 day date PRIMARY KEY, result jsonb NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS stock.desk_plan (
 symbol text PRIMARY KEY, price double precision NOT NULL CHECK(price>0),
 version text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now());
ALTER TABLE stock.desk_plan ADD COLUMN IF NOT EXISTS stop double precision CHECK(stop>0);
ALTER TABLE stock.desk_plan ADD COLUMN IF NOT EXISTS target double precision CHECK(target>0);
CREATE TABLE IF NOT EXISTS stock.desk_bar (
 symbol text NOT NULL, at timestamptz NOT NULL, open double precision, high double precision,
 low double precision, close double precision, volume double precision, PRIMARY KEY(symbol,at));
CREATE TABLE IF NOT EXISTS stock.desk_bar_sync (
 symbol text PRIMARY KEY, attempted_at timestamptz NOT NULL, succeeded_at timestamptz,
 error text);
CREATE TABLE IF NOT EXISTS stock.desk_alert (
 id bigserial PRIMARY KEY, symbol text NOT NULL, at timestamptz NOT NULL,
 price double precision NOT NULL, level double precision NOT NULL, direction text NOT NULL,
 version text NOT NULL, source text NOT NULL, delivery text NOT NULL, tries int NOT NULL DEFAULT 0,
 UNIQUE(symbol,at,version));
"""
_task = None


def configure(db_getter, symbols, evaluate):
    global _db, _symbols, _evaluate
    _db, _symbols, _evaluate = db_getter, symbols, evaluate


def last_session(now=None):
    now = pd.Timestamp(now).tz_convert(NY) if now is not None else pd.Timestamp.now(tz=NY)
    day = CALENDAR.date_to_session(now.date(), direction="previous")
    if now < CALENDAR.session_close(day) + 3 * STEP:
        day = CALENDAR.previous_session(day)
    return day.date()


def expected(now):
    now = pd.Timestamp(now)
    day = now.astimezone(NY).date()
    if not CALENDAR.is_session(day):
        return None
    end = now.floor("5min")
    if CALENDAR.session_open(day) < end <= CALENDAR.session_close(day):
        return end
    return None


def _quote_end(now):
    # 분봉은 장 마감과 동시에 마지막 봉을 기대한다. 일봉 확정 대기 15분은 적용하지 않는다.
    return expected(now) or CALENDAR.session_close(last_session(now + 3 * STEP))


def universe():
    stocks = {}
    for index, slug, sector, size in [
        ("NASDAQ100", "List_of_NASDAQ-100_companies", 3, 100),
        ("SP500", "List_of_S%26P_500_companies", 2, 500),
    ]:
        response = httpx.get("https://en.wikipedia.org/wiki/" + slug, follow_redirects=True,
                             headers={"User-Agent": "Kaspflow/1.0 (personal research)"}, timeout=15)
        response.raise_for_status()
        table = BeautifulSoup(response.text, "html.parser").select_one("table#constituents")
        members = {}
        for row in table.select("tr")[1:]:
            cells = row.find_all("td")
            symbol = market.clean_symbol(cells[0].get_text(strip=True).replace(".", "-"))
            members[symbol] = cells[sector].get_text(strip=True)
        if not size - 3 <= len(members) <= size + 10:
            raise ValueError("지수 구성 종목 수 이상")
        for symbol, industry in members.items():
            stock = stocks.setdefault(symbol, {"indices": []})
            stock["indices"].append(index)
            stock["sector"] = industry
    return stocks


def merge(old, new, split=1.0):
    if old.empty or new.empty:
        return new if old.empty else old
    common = old.index.intersection(new.index)
    if common.empty:
        raise ValueError("보정가를 대조할 거래일이 없습니다")
    day = common[-1]
    prefix = old.loc[old.index < new.index[0]].copy()
    prefix[OHLCV[:4]] *= new.at[day, "Close"] / old.at[day, "Close"]
    prefix["Volume"] *= split
    return pd.concat([prefix, new])


def _fill_last_close(tk, h, day):
    # Yahoo 일봉 마지막 행에 종가만 빠질 때 동일 거래일 마감 시세로만 채운다.
    if h.index[-1].date() == day and pd.isna(h.Close.iloc[-1]):
        meta = tk.history_metadata
        stamp, price = meta.get("regularMarketTime"), meta.get("regularMarketPrice")
        closed = CALENDAR.session_close(day)
        if (stamp is not None and closed <= stamp < closed + STEP and price is not None
                and h.Low.iloc[-1] <= price <= h.High.iloc[-1]):
            h.loc[h.index[-1], ["Close", "Adj Close"]] = price


def _daily(symbol, day, old):
    import yfinance as yf
    tk = yf.Ticker(symbol)
    args = {"period": "10y"} if old.empty else {
        "start": old.index[-1].date() - timedelta(days=10), "end": day + timedelta(days=1)}
    h = tk.history(**args, interval="1d", auto_adjust=False, timeout=10)
    if h.empty:
        return old
    h.index = h.index.tz_localize(None)
    _fill_last_close(tk, h, day)
    split = 1.0
    if not old.empty and "Stock Splits" in h:
        split = h.loc[h.index > old.index[-1], "Stock Splits"].replace(0, 1).prod()
    h = yf.utils.auto_adjust(h).loc[:str(day), OHLCV].dropna()
    h = h[(h.Close > 0) & (h.Volume >= 0)]
    if not old.empty and not h.empty and old.index.intersection(h.index).empty:
        return _daily(symbol, day, pd.DataFrame())
    return merge(old, h, split)


def _raw_daily(symbol, day, old):
    import yfinance as yf
    tk = yf.Ticker(symbol)
    args = {"period": "10y"} if old.empty else {
        "start": old.index[-1].date() - timedelta(days=10), "end": day + timedelta(days=1)}
    h = tk.history(**args, interval="1d", auto_adjust=False, actions=True, timeout=10)
    if h.empty:
        return old
    h.index = h.index.tz_localize(None)
    _fill_last_close(tk, h, day)
    for col in ("Dividends", "Stock Splits"):
        if col not in h:
            h[col] = 0.0
        else:
            h[col] = h[col].fillna(0.0)
    h = h.loc[:str(day), RAW_COLS].dropna(subset=OHLCV)
    h = h[(h.Close > 0) & (h.Volume >= 0)]
    if old.empty:
        return h
    combined = pd.concat([old, h])
    combined = combined.loc[~combined.index.duplicated(keep="last")].sort_index()
    return combined


def _raw_frame(data):
    idx = pd.to_datetime(data["t"])
    n = len(idx)
    return pd.DataFrame({
        "Open": data["o"], "High": data["h"], "Low": data["l"], "Close": data["c"], "Volume": data["v"],
        "Dividends": data.get("div") or [0.0] * n, "Stock Splits": data.get("split") or [0.0] * n,
    }, index=idx, dtype=float)


def history(db, symbol, *, adjusted: bool = True):
    symbol = market.clean_symbol(symbol)
    day = last_session()
    if not adjusted:
        key = "desk:raw_daily:" + symbol
        data = db.get(key, 30 * 86400)
        old = _raw_frame(data).loc[:str(day)] if data else pd.DataFrame(columns=RAW_COLS)
        if not old.empty and old.index[-1].date() == day:
            return old
        h = _raw_daily(symbol, day, old)
        if not h.empty and h is not old:
            payload = {k: h[col].round(6).tolist() for k, col in zip(("o", "h", "l", "c", "v", "div", "split"), RAW_COLS)}
            db.set(key, {**payload, "t": h.index.strftime("%Y-%m-%d").tolist()})
        return h
    key = "desk:daily:" + symbol
    data = db.get(key, 30 * 86400)
    old = market.frame(data).loc[:str(day)] if data else pd.DataFrame(columns=OHLCV)
    if not old.empty and old.index[-1].date() == day:
        return old
    if old.empty and (seed := db.get("yf:prices:" + symbol, 3600)):
        # 공개 화면의 캐시는 정규장 중에 만들어진 미완성 일봉일 수 있다.
        old = market.frame(seed).loc[:str(day - timedelta(days=1))]
    h = _daily(symbol, day, old)
    if not h.empty and h is not old:
        data = {k: h[col].round(6).tolist() for k, col in zip("ohlcv", OHLCV)}
        db.set(key, {**data, "t": h.index.strftime("%Y-%m-%d").tolist()})
    return h


def changes(active, previous, held):
    if previous is None:
        return "첫 관측", [], []
    entered = sorted(set(active) - set(previous))
    exited = sorted(set(previous) - set(active))
    if held and exited:
        status = "청산 검토"
    elif entered:
        status = "진입"
    elif exited:
        status = "조건 해제"
    else:
        status = "유지" if active else "관망"
    return status, entered, exited


def _targets(db):
    held = set(_symbols(db))
    watched = {w["symbol"] for w in db.list_watchlist()}
    with db.pool.connection() as c:
        plans = {r[0] for r in c.execute("SELECT symbol FROM stock.desk_plan")}
    return held, watched, plans


def _inspect(db, day, row, previous):
    symbol = row["symbol"]
    result = dict(row, price=None, active=[], entered=[], exited=[], status="누락")
    try:
        h = history(db, symbol)
        if h.empty or h.index[-1].date() != day:
            return result
        result["price"] = float(h.Close.iloc[-1])
        if len(h) < 200 or not h.index[-200:].equals(CALENDAR.sessions_in_range(h.index[-200], day)):
            return dict(result, status="자료 부족")
        active, missing = _evaluate(db, h, symbol=symbol, with_missing=True)
        active = sorted(set(active) | (set(previous or []) & set(missing)))
        status, entered, exited = changes(active, previous, row["held"])
        return dict(result, active=active, status=status, entered=entered, exited=exited,
                    missing_fundamentals=missing)
    except Exception:
        log.exception("일봉 검색 실패 %s", symbol)
        return result


def _load(db, before=None):
    with db.pool.connection() as c:
        row = c.execute("SELECT result,updated_at FROM stock.desk_scan WHERE day < %s "
                        "ORDER BY day DESC LIMIT 1", (before or "infinity",)).fetchone()
    return row or (dict(date=None, total=0, success=0, missing=0, elapsed=0, rows=[], error=None), None)


def _save(db, result):
    with db.pool.connection() as c:
        c.execute("INSERT INTO stock.desk_scan(day,result) VALUES (%s,%s) ON CONFLICT(day) "
                  "DO UPDATE SET result=excluded.result,updated_at=now()", (result["date"], Jsonb(result)))


async def _scan(db, day, manual):
    start = time.monotonic()
    last, _ = await asyncio.to_thread(_load, db)
    same = last["date"] == str(day)
    result = dict(last, date=str(day), error=None, attempts=last.get("attempts", 0)+1 if same else 1)
    if not same:
        result.update(rows=[], total=0, success=0, missing=0, elapsed=0)
    try:
        stocks = await asyncio.to_thread(universe)
        held, watched, plans = await asyncio.to_thread(_targets, db)
        for symbol in held | watched | plans:
            stocks.setdefault(symbol, {"indices": [], "sector": ""})
        prior, _ = await asyncio.to_thread(_load, db, day)
        previous = {}
        if prior["date"] == str(CALENDAR.previous_session(day).date()):
            previous = {r["symbol"]: r["active"] for r in prior["rows"] if r["status"] not in ("누락", "자료 부족")}
        rows = {r["symbol"]: r for r in result["rows"] if r["symbol"] in stocks}
        todo = []
        for symbol in sorted(stocks, key=lambda s: (s not in held, s not in watched, s)):
            info = dict(stocks[symbol], symbol=symbol, held=symbol in held, watched=symbol in watched)
            if manual or symbol not in rows or rows[symbol]["status"] == "누락":
                todo.append(info)
        result["total"] = len(stocks)
        for i in range(0, len(todo), 3):
            batch = await asyncio.gather(*(asyncio.to_thread(_inspect, db, day, r, previous.get(r["symbol"]))
                                           for r in todo[i:i+3]))
            rows.update({r["symbol"]: r for r in batch})
            result.update(rows=list(rows.values()), elapsed=round(time.monotonic()-start, 1),
                          missing=sum(r["status"] == "누락" for r in rows.values()))
            result["success"] = len(rows) - result["missing"]
            if i % 15 == 0:
                await asyncio.to_thread(_save, db, result)
            await asyncio.sleep(.5)
    except Exception:
        log.exception("지수 검색 실패")
        result["error"] = "종목 목록 또는 시세를 불러오지 못했습니다. 잠시 후 다시 시도하세요."
    await asyncio.to_thread(_save, db, result)


def _running():
    return _task is not None and not _task.done()


@router.get("/scan")
def scan_result():
    result, _ = _load(_db())
    result["rows"].sort(key=lambda r: (r["status"] != "청산 검토", r["status"] != "누락",
                                        r["status"] != "진입", not r["held"], r["symbol"]))
    return dict(result, running=_running())


@router.post("/scan")
async def start_scan(manual: bool = True):
    global _task
    if not _running():
        _task = asyncio.create_task(_scan(_db(), last_session(), manual))
    return {"running": True}


def _push_url(c):
    if os.getenv("NTFY_URL"):
        return os.environ["NTFY_URL"]
    row = c.execute("SELECT topic FROM stock.desk_push WHERE id AND enabled").fetchone()
    return f"https://ntfy.sh/{row[0]}" if row else None


def notify(db, title: str, message: str) -> bool:
    """알림 채널(ntfy)이 켜져 있으면 UTF-8 본문으로 메시지를 보낸다. 실패해도 호출자를 막지 않는다."""
    try:
        with db.pool.connection() as c:
            url = _push_url(c)
        if not url:
            return False
        body = f"[{title}]\n{message}" if title else message
        httpx.post(url, content=body.encode("utf-8"), timeout=5).raise_for_status()
        return True
    except Exception:
        log.warning("ntfy 알림 전송 실패: %s", title, exc_info=True)
        return False


def crossing(df, end, level):
    before = end - STEP
    if before == CALENDAR.session_open(end.astimezone(NY).date()):
        before = CALENDAR.session_close(CALENDAR.previous_session(before.astimezone(NY).date()))
    if before not in df.index or end not in df.index:
        return None
    previous, current = df.at[before, "Close"], df.at[end, "Close"]
    if previous < level <= current:
        return "up"
    if previous > level >= current:
        return "down"
    return None


def clean_minutes(df, now):
    if df.empty:
        return pd.DataFrame(columns=OHLCV, index=pd.DatetimeIndex([], tz="UTC"))
    h = df[OHLCV].copy()
    h.index = pd.to_datetime(h.index, utc=True)
    h = h.sort_index().loc[lambda f: ~f.index.duplicated(keep="last")]
    h = h.loc[(h.index <= now.floor("5min")) & (h.index == h.index.floor("5min"))]
    if h.empty:
        return h
    valid = (np.isfinite(h).all(axis=1) & (h[OHLCV[:4]] > 0).all(axis=1) & (h.Volume >= 0)
             & (h.Low <= h[["Open", "Close"]].min(axis=1))
             & (h.High >= h[["Open", "Close"]].max(axis=1)))
    regular = CALENDAR.minutes_in_range(h.index[0] - STEP, h.index[-1])
    return h.loc[valid & (h.index - STEP).isin(regular)]


def _minutes(symbol, now, period="5d"):
    import yfinance as yf
    h = yf.Ticker(symbol).history(period=period, interval="5m", prepost=False, auto_adjust=False, timeout=8)
    if h.empty:
        return clean_minutes(h, now)
    h.index = h.index.tz_convert("UTC") + STEP  # Yahoo 인덱스는 봉 시작 시각이다.
    return clean_minutes(h, now)


def store_minutes(c, symbol, df):
    if not df.empty:
        with c.cursor() as cur:
            cur.executemany("INSERT INTO stock.desk_bar VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                            [(symbol, dt.to_pydatetime(), *values) for dt, *values in df.itertuples(name=None)])


def backfill(db, symbol, force=False):
    """최초·주간 복구 시 무료 최근 60일 범위를 조회. 기존 봉과 알림 이력은 유지한다."""
    with db.pool.connection() as c:
        claim = c.execute("""
            INSERT INTO stock.desk_bar_sync(symbol,attempted_at) VALUES (%s,now())
            ON CONFLICT(symbol) DO UPDATE SET attempted_at=now(),error=NULL
            WHERE %s OR stock.desk_bar_sync.attempted_at < now()-interval '1 day'
              AND (stock.desk_bar_sync.succeeded_at IS NULL
                OR stock.desk_bar_sync.succeeded_at < now()-interval '7 days')
            RETURNING attempted_at
            """, (symbol, force)).fetchone()
    if not claim:
        return
    error = None
    try:
        df = _minutes(symbol, pd.Timestamp.now(tz="UTC"), period="60d")
        if df.empty:
            raise ValueError("Yahoo Finance 최근 5분봉이 없습니다.")
        with db.pool.connection() as c:
            store_minutes(c, symbol, df)
            c.execute("UPDATE stock.desk_bar_sync SET succeeded_at=now(),error=NULL WHERE symbol=%s AND attempted_at=%s",
                      (symbol, claim[0]))
    except Exception:
        log.exception("분봉 과거 범위 수집 실패 %s", symbol)
        error = "무료 5분봉 공급원에서 데이터를 받지 못했습니다."
        with db.pool.connection() as c:
            c.execute("UPDATE stock.desk_bar_sync SET error=%s WHERE symbol=%s AND attempted_at=%s",
                      (error, symbol, claim[0]))
    return error


def record(c, symbol, df, end):
    store_minutes(c, symbol, df)
    if end is None or df.empty or df.index[-1] != end:
        return
    plan = c.execute("SELECT price,version,stop,target FROM stock.desk_plan WHERE symbol=%s AND updated_at<=%s",
                     (symbol, (end-STEP).to_pydatetime())).fetchone()
    if not plan:
        return
    for level, label, required_direction in ((plan[0], "", None), (plan[2], "손절", "down"), (plan[3], "목표", "up")):
        if level is None:
            continue
        direction = crossing(df, end, level)
        if direction is None or (required_direction and direction != required_direction):
            continue
        delivery = "대기" if _push_url(c) else "기록"
        version = f"{plan[1]} · {label}" if label else plan[1]
        c.execute("INSERT INTO stock.desk_alert(symbol,at,price,level,direction,version,source,delivery) "
                  "VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
                  (symbol, end.to_pydatetime(), float(df.at[end, "Close"]), level, direction, version, SOURCE, delivery))


def _poll(db, symbol):
    try:
        now = pd.Timestamp.now(tz="UTC")
        df = _minutes(symbol, now)
        if not df.empty:
            with db.pool.connection() as c, c.transaction():
                record(c, symbol, df, expected(pd.Timestamp.now(tz="UTC")))
    except Exception:
        log.exception("분봉 수집 실패 %s", symbol)


def _deliver(db):
    with db.pool.connection() as c:
        url = _push_url(c)
        if not url:
            c.execute("UPDATE stock.desk_alert SET delivery='취소' WHERE delivery='대기'")
            return
        with c.cursor(row_factory=dict_row) as cur:
            rows = cur.execute("SELECT * FROM stock.desk_alert WHERE delivery='대기' ORDER BY id LIMIT 20").fetchall()
    for row in rows:
        direction = "상향" if row["direction"] == "up" else "하향"
        at = pd.Timestamp(row["at"]).tz_convert("Asia/Seoul")
        body = (f"{row['symbol']} ${row['price']:.2f} · 기준 ${row['level']:.2f} {direction} 돌파\n"
                f"{at:%Y-%m-%d %H:%M} KST · {row['source']} · {row['version']} · #{row['id']}")
        try:
            httpx.post(url, content=body.encode(), timeout=5).raise_for_status()
            status = "발송"
        except httpx.HTTPError:
            status = "실패" if row["tries"] >= 4 else "대기"
        with db.pool.connection() as c:
            c.execute("UPDATE stock.desk_alert SET delivery=%s,tries=tries+1 WHERE id=%s", (status, row["id"]))


class Plan(BaseModel):
    price: float | None = Field(gt=0, allow_inf_nan=False)
    version: str = Field(default="직접 설정", min_length=1, max_length=120)
    stop: float | None = Field(default=None, gt=0, allow_inf_nan=False)
    target: float | None = Field(default=None, gt=0, allow_inf_nan=False)


def _symbol(raw):
    try:
        return market.clean_symbol(raw)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/plans/{symbol}")
def plan(symbol: str, body: Plan):
    symbol = _symbol(symbol)
    if body.price is not None:
        if (body.stop is not None and body.stop >= body.price) or (body.target is not None and body.target <= body.price):
            raise HTTPException(422, "손절가 < 진입가 < 목표가 순서로 입력해 주세요.")
    with _db().pool.connection() as c:
        if body.price is None:
            c.execute("DELETE FROM stock.desk_plan WHERE symbol=%s", (symbol,))
        else:
            c.execute("INSERT INTO stock.desk_plan(symbol,price,version,stop,target) VALUES (%s,%s,%s,%s,%s) "
                      "ON CONFLICT(symbol) DO UPDATE SET price=excluded.price,version=excluded.version,stop=excluded.stop,target=excluded.target,updated_at=now()",
                      (symbol, body.price, body.version, body.stop, body.target))
    return {"symbol": symbol, **body.model_dump()}


@router.get("/bars/{symbol}")
def bars(symbol: str):
    symbol = _symbol(symbol)
    db = _db()
    with db.pool.connection() as c:
        row = c.execute("SELECT max(at) FROM stock.desk_bar WHERE symbol=%s", (symbol,)).fetchone()
    now = pd.Timestamp.now(tz="UTC")
    if row[0] is None or row[0] < _quote_end(now):
        _poll(db, symbol)
    with db.pool.connection() as c, c.cursor(row_factory=dict_row) as cur:
        return cur.execute("SELECT extract(epoch FROM at)::bigint AS time,open,high,low,close,volume "
                           "FROM stock.desk_bar WHERE symbol=%s ORDER BY at DESC LIMIT 2000", (symbol,)).fetchall()[::-1]


@router.get("/alerts")
def alerts():
    db = _db()
    targets = sorted(set.union(*_targets(db)))
    now = pd.Timestamp.now(tz="UTC")
    end = _quote_end(now)
    with db.pool.connection() as c, c.cursor(row_factory=dict_row) as cur:
        plans = cur.execute("SELECT * FROM stock.desk_plan ORDER BY symbol").fetchall()
        events = cur.execute("SELECT * FROM stock.desk_alert ORDER BY at DESC,id DESC LIMIT 200").fetchall()
        quotes = cur.execute("SELECT t.symbol,q.at,q.close AS price FROM unnest(%s::text[]) AS t(symbol) "
                             "LEFT JOIN LATERAL (SELECT at,close FROM stock.desk_bar WHERE symbol=t.symbol "
                             "ORDER BY at DESC LIMIT 1) q ON true", (targets,)).fetchall()
        for q in quotes:
            q["stale"] = q["at"] is None or q["at"] < end
        return dict(plans=plans, alerts=events, quotes=quotes, push=bool(_push_url(c)), source=SOURCE)


def _due(db, now):
    last, updated = _load(db)
    if last["date"] != str(last_session(now)):
        return True
    incomplete = bool(last["error"] or last["missing"])
    if not last["error"] and len(last["rows"]) < last["total"]:
        return True  # 검색 도중 재시작했다면 저장된 종목부터 곧바로 이어간다.
    return incomplete and last["attempts"] < 4 and now - updated >= pd.Timedelta(minutes=15)


async def loop():
    last_end = None
    last_backfill = None
    try:
        while True:
            try:
                now = pd.Timestamp.now(tz="UTC")
                db = _db()
                if not _running() and await asyncio.to_thread(_due, db, now):
                    await start_scan(False)
                end = expected(now)
                if end is not None and end != last_end and now - end >= pd.Timedelta(seconds=30):
                    targets = sorted(set.union(*await asyncio.to_thread(_targets, db)))
                    for i in range(0, len(targets), 3):
                        await asyncio.gather(*(asyncio.to_thread(_poll, db, s) for s in targets[i:i+3]))
                    last_end = end
                await asyncio.to_thread(_deliver, db)
                if end is None and (last_backfill is None or now - last_backfill >= pd.Timedelta(hours=1)):
                    targets = sorted(set.union(*await asyncio.to_thread(_targets, db)))
                    for i in range(0, len(targets), 3):
                        await asyncio.gather(*(asyncio.to_thread(backfill, db, s) for s in targets[i:i+3]))
                    last_backfill = now
            except Exception:
                log.exception("데스크 감시 실패")
            await asyncio.sleep(60)
    finally:
        if _running():
            _task.cancel()
            await asyncio.gather(_task, return_exceptions=True)
