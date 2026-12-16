import json
import math
import sqlite3
from contextlib import closing
from decimal import ROUND_HALF_UP, Decimal

from .agents import deliberate
from .scorecard import score, views
from .source import MARKET, snapshot, utcnow

START_CENTS = 1_000_000
BOOKS = ("agent", "baseline")
MAX_ENTRY_BPS = 1000
VOL_BUDGET_BPS = 300
BENCHMARK = "SPY"
FEE = Decimal("0.0005")
SLIPPAGE = Decimal("0.0005")
INPUT_VERSION = 3
HISTORY_SESSIONS = 5
CHART_LOOKBACK = 60
HISTORY_KEYS = {
    "technical.above_50", "technical.above_200", "technical.rsi14", "technical.adx",
    "technical.macd_hist", "technical.rel_strength_6m", "risk.vol_1y", "risk.atr_pct",
    "technical.ret_1m", "technical.ret_3m", "technical.ret_12m",
    "quality.score", "valuation.score", "consensus.score", "news.score",
}


def entry_limit(vol):
    valid = type(vol) in (int, float) and 0 < vol and math.isfinite(vol)
    cap, reason = 0, "missing_vol"
    if valid:
        cap = int(min(MAX_ENTRY_BPS, Decimal(VOL_BUDGET_BPS) / Decimal(str(vol))))
        reason = "vol_limit" if cap < MAX_ENTRY_BPS else "position_limit"
    return {
        "annual_vol": vol if valid else None,
        "vol_budget_bps": VOL_BUDGET_BPS,
        "entry_bps": cap,
        "reason": reason,
    }



def connect(path):
    db = sqlite3.connect(path, timeout=30)
    db.row_factory = sqlite3.Row
    db.executescript("""
    PRAGMA foreign_keys=ON;
    CREATE TABLE IF NOT EXISTS decisions(
      id TEXT PRIMARY KEY, symbol TEXT, horizon TEXT, day TEXT, trade_day TEXT,
      decided_at TEXT, model TEXT, snapshot TEXT, opinions TEXT, agent TEXT, baseline TEXT,
      UNIQUE(symbol,horizon,day));
    CREATE TABLE IF NOT EXISTS decision_evidence(
      decision_id TEXT NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
      role TEXT NOT NULL, evidence_key TEXT NOT NULL, value_json TEXT NOT NULL, input_order INTEGER NOT NULL,
      citation_rank INTEGER CHECK(citation_rank BETWEEN 1 AND 3),
      PRIMARY KEY(decision_id,role,evidence_key));
    CREATE INDEX IF NOT EXISTS cited_evidence ON decision_evidence(role,evidence_key)
      WHERE citation_rank IS NOT NULL;
    CREATE TABLE IF NOT EXISTS marks(
      symbol TEXT, horizon TEXT, day TEXT, book TEXT, cash INTEGER, shares INTEGER, equity INTEGER,
      delta INTEGER, fill TEXT, fee INTEGER, close TEXT, PRIMARY KEY(symbol,horizon,day,book));
    CREATE TABLE IF NOT EXISTS usage(day TEXT,tokens INTEGER);
    CREATE TABLE IF NOT EXISTS bars(
      symbol TEXT, day TEXT, open TEXT, close TEXT, split REAL, PRIMARY KEY(symbol,day));
    CREATE TABLE IF NOT EXISTS chart_history(
      symbol TEXT, day TEXT, close TEXT NOT NULL, PRIMARY KEY(symbol,day));
    CREATE TABLE IF NOT EXISTS decision_batches(
      started_at TEXT PRIMARY KEY, day TEXT NOT NULL, finished INTEGER NOT NULL DEFAULT 0,
      source_error INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS batch_symbols(
      started_at TEXT NOT NULL REFERENCES decision_batches(started_at),
      symbol TEXT NOT NULL, status TEXT NOT NULL, PRIMARY KEY(started_at,symbol));
    CREATE TABLE IF NOT EXISTS control(
      id INTEGER PRIMARY KEY CHECK(id=1), halted INTEGER NOT NULL, reason TEXT, since TEXT);
    CREATE TABLE IF NOT EXISTS events(at TEXT, kind TEXT, reason TEXT);
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    """)
    return db


def mode(db):
    """'replay' for a ledger of stored analyses replayed through the agents, else 'live'."""
    row = db.execute("SELECT value FROM meta WHERE key='mode'").fetchone()
    return row[0] if row else "live"


def mark_replay(db):
    if mode(db) != "replay" and db.execute("SELECT 1 FROM decisions LIMIT 1").fetchone():
        raise ValueError("운영 원장에는 재생 백테스트를 기록할 수 없습니다. 별도 DB를 사용하세요")
    with db:
        db.execute("INSERT OR REPLACE INTO meta VALUES ('mode','replay')")


def halted(db):
    row = db.execute("SELECT reason,since FROM control WHERE id=1 AND halted=1").fetchone()
    return dict(row) if row else None


def ensure_running(db):
    state = halted(db)
    if state:
        raise ValueError(f"원장 정지 중 · {state['reason']} ({state['since']}). resume 후 다시 실행하세요")


def halt(db, reason, now=utcnow):
    if not reason.strip():
        raise ValueError("정지 사유가 필요합니다")
    at = now().isoformat()
    with db:
        db.execute("INSERT OR REPLACE INTO control VALUES (1,1,?,?)", (reason.strip(), at))
        db.execute("INSERT INTO events VALUES (?,?,?)", (at, "halt", reason.strip()))


def resume(db, now=utcnow):
    at = now().isoformat()
    with db:
        db.execute("INSERT OR REPLACE INTO control VALUES (1,0,NULL,?)", (at,))
        db.execute("INSERT INTO events VALUES (?,?,NULL)", (at, "resume"))


def record(db, run, model, ask, clock=utcnow, *, input_policy="core"):
    ensure_running(db)
    existing = db.execute(
        "SELECT * FROM decisions WHERE id=? OR (symbol=? AND horizon=? AND day=?)",
        (run["run_id"], run["symbol"], run["horizon"], run["quote"]["as_of"]),
    ).fetchone()
    if existing:
        return existing["id"]
    snap = snapshot(run, clock())
    snap["entry_limit"] = entry_limit(snap["evidence"].get("risk.vol_1y"))
    snap["input_version"] = INPUT_VERSION
    snap["input_policy"] = input_policy
    # Use only completed earlier decisions for this symbol and horizon.
    for prior in db.execute("""
        SELECT day,agent,snapshot FROM decisions
        WHERE symbol=? AND horizon=? AND day<? AND julianday(decided_at)<julianday(?)
        ORDER BY day DESC LIMIT ?
    """, (snap["symbol"], snap["horizon"], snap["day"], snap["as_of"], HISTORY_SESSIONS)):
        prefix = f'history.{prior["day"]}.'
        snap["evidence"][prefix + "committee.action"] = prior["agent"]
        for key, value in json.loads(prior["snapshot"])["evidence"].items():
            if key in HISTORY_KEYS or (key.startswith("strategies.") and key.endswith(".vote")):
                snap["evidence"][prefix + key] = value
    inputs = {}
    opinions = deliberate(snap, ask, inputs)
    decided = clock()
    snapshot(run, decided)  # The last agent may have finished after the opening bell.
    with db:
        db.execute(
            "INSERT INTO decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                snap["run_id"],
                snap["symbol"],
                snap["horizon"],
                snap["day"],
                snap["next_day"],
                decided.isoformat(),
                model,
                json.dumps(snap, ensure_ascii=False),
                json.dumps(opinions, ensure_ascii=False),
                opinions["committee"]["action"],
                snap["baseline"],
            ),
        )
        for role, keys in inputs.items():
            ranks = {key: i for i, key in enumerate(opinions[role]["evidence"], 1)}
            db.executemany("INSERT INTO decision_evidence VALUES (?,?,?,?,?,?)", (
                (snap["run_id"], role, key, json.dumps(snap["evidence"][key], ensure_ascii=False), i, ranks.get(key))
                for i, key in enumerate(keys, 1)
            ))
    return snap["run_id"]


def cents(dollars):
    return int((dollars * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def price(value):
    number = Decimal(str(value))
    if not number.is_finite() or number <= 0:
        raise ValueError("양수인 시세 필요")
    return number


def buy_order(opening, cash, entry_bps):
    fill = opening * (1 + SLIPPAGE)
    budget = Decimal(cash) * entry_bps / 1_000_000
    return fill, int(budget / (fill * (1 + FEE)))


def mark(db, symbol, horizon, day, opening, closing, split, now):
    opening, closing = price(opening), price(closing)
    if not math.isfinite(split) or split < 0:
        raise ValueError("분할 비율 오류")
    if not MARKET.is_session(day) or MARKET.session_close(day) > now:
        raise ValueError("마감된 정규 거래일만 평가합니다")
    with db:
        db.execute("BEGIN IMMEDIATE")
        ensure_running(db)
        last = db.execute(
            "SELECT max(day) FROM marks WHERE symbol=? AND horizon=?", (symbol, horizon)
        ).fetchone()[0]
        if last and day <= last:
            return
        expected = (
            str(MARKET.next_session(last).date())
            if last
            else db.execute(
                "SELECT min(trade_day) FROM decisions WHERE symbol=? AND horizon=?", (symbol, horizon)
            ).fetchone()[0]
        )
        if day != expected:
            raise ValueError(f"다음 평가일 {expected}, 입력 {day}")
        decision = db.execute(
            "SELECT agent,baseline,snapshot FROM decisions WHERE symbol=? AND horizon=? AND trade_day=?",
            (symbol, horizon, day),
        ).fetchone()
        # Decisions recorded under the original policy must settle with its fixed 10% cap.
        snapshot_data = json.loads(decision["snapshot"]) if decision else {}
        entry_bps = snapshot_data.get("entry_limit", {}).get("entry_bps", 1000)
        for book in BOOKS:
            prior = db.execute(
                "SELECT cash,shares FROM marks WHERE symbol=? AND horizon=? AND day=? AND book=?",
                (symbol, horizon, last, book),
            ).fetchone()
            cash, shares = tuple(prior) if prior else (START_CENTS, 0)
            if split and shares:
                raise ValueError("보유 중 분할 발생. 수정 시세와 기존 원장 대조 필요")
            action = decision[book] if decision else "hold"
            delta, fee, fill = 0, 0, None
            if action == "buy" and shares == 0:
                fill, delta = buy_order(opening, cash, entry_bps)
            elif action == "sell" and shares:
                fill = opening * (1 - SLIPPAGE)
                delta = -shares
            if delta:
                gross = cents(delta * fill)
                fee = cents(abs(delta) * fill * FEE)
                cash -= gross + fee
                shares += delta
            equity = cash + cents(closing * shares)
            db.execute(
                "INSERT INTO marks VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    symbol,
                    horizon,
                    day,
                    book,
                    cash,
                    shares,
                    equity,
                    delta,
                    str(fill) if delta else None,
                    fee,
                    str(closing),
                ),
            )


def settle(db, now, load_bars):
    ensure_running(db)
    groups = db.execute("""SELECT d.symbol,d.horizon,min(d.trade_day) AS first_day,
      (SELECT max(m.day) FROM marks m WHERE m.symbol=d.symbol AND m.horizon=d.horizon) AS latest
      FROM decisions d GROUP BY d.symbol,d.horizon ORDER BY d.symbol,d.horizon""").fetchall()
    end = now.date().isoformat()

    def closed(start):
        if str(start)[:10] > end:
            return []
        return [str(d.date()) for d in MARKET.sessions_in_range(start, end) if MARKET.session_close(d) <= now]

    # Fetch every closed session since each symbol's first trade day that has no stored bar,
    # so ledgers created before bars were kept gain the history the scorecard needs.
    firsts = {}
    for symbol, _, first, _ in groups:
        firsts[symbol] = min(firsts.get(symbol, first), first)
    if firsts:
        firsts[BENCHMARK] = min(firsts.values())
    stored = {tuple(row) for row in db.execute("SELECT symbol,day FROM bars")}
    fresh = []
    for symbol, first in firsts.items():
        missing = [day for day in closed(first) if (symbol, day) not in stored]
        if not missing:
            continue
        wanted = set(missing)
        for day, (opening, closing, split) in load_bars(symbol, missing[0], missing[-1]).items():
            try:
                bar = (str(price(opening)), str(price(closing)), float(split))
            except (ValueError, TypeError, ArithmeticError):
                continue  # An unusable bar stays missing; marking that day stops below.
            if day in wanted and math.isfinite(bar[2]) and bar[2] >= 0:
                fresh.append((symbol, day, *bar))
    with db:
        db.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?)", fresh)
    bars = {(r[0], r[1]): tuple(r)[2:] for r in db.execute("SELECT * FROM bars")}
    count = 0
    for symbol, horizon, first, latest in groups:
        for day in closed(MARKET.next_session(latest) if latest else first):
            if (symbol, day) not in bars:
                raise ValueError(f"{symbol} {day} 시세 누락")
            if (BENCHMARK, day) not in bars:
                raise ValueError(f"기준 지수 {BENCHMARK} {day} 시세 누락")
            mark(db, symbol, horizon, day, *bars[symbol, day], now)
            count += 1
    return count


def resettle(db, now, load_bars):
    """Recompute a replay ledger's marks from its decisions and stored bars.

    A rerun can add a decision for a session that was already settled (its
    first attempt failed). Marks are derived data there, so they are rebuilt
    rather than left blind to it. A live ledger never needs this: its decisions
    are recorded before their session opens."""
    if mode(db) != "replay":
        raise ValueError("재생 백테스트 원장만 다시 정산할 수 있습니다")
    # Reuse the ordinary settlement path and publish only a complete rebuild.
    with closing(connect(":memory:")) as scratch:
        db.backup(scratch)
        with scratch:
            scratch.execute("DELETE FROM marks")
        count = settle(scratch, now, load_bars)
        with db:
            db.execute("DELETE FROM marks")
            db.executemany("INSERT INTO marks VALUES (?,?,?,?,?,?,?,?,?,?,?)", scratch.execute("SELECT * FROM marks"))
            db.executemany("INSERT OR IGNORE INTO bars VALUES (?,?,?,?,?)", scratch.execute("SELECT * FROM bars"))
    return count


def market_bars(symbol, first, last):
    from datetime import date, timedelta

    import yfinance as yf

    frame = yf.Ticker(symbol).history(
        start=first,
        end=date.fromisoformat(last) + timedelta(days=1),
        auto_adjust=False,
        actions=True,
        raise_errors=True,
    )
    return {
        str(day.date()): (bar["Open"], bar["Close"], bar["Stock Splits"]) for day, bar in frame.iterrows()
    }


def refresh_chart_history(db, load_bars, warn):
    symbols = db.execute("""
        SELECT symbol,min(day) AS first_day FROM decisions
        WHERE model!='demo-script' GROUP BY symbol
    """).fetchall()
    for symbol, first_day in symbols:
        if db.execute("SELECT 1 FROM chart_history WHERE symbol=? AND day=?", (symbol, first_day)).fetchone():
            continue
        first = str(MARKET.session_offset(first_day, -CHART_LOOKBACK).date())
        sessions = {str(day.date()) for day in MARKET.sessions_in_range(first, first_day)}
        try:
            history = load_bars(symbol, first, first_day)
        except Exception as exc:
            warn(f"{symbol} 과거 차트 조회 실패 · {exc}")
            continue
        with db:
            for day, (_, close, _) in history.items():
                if day not in sessions:
                    continue
                try:
                    value = str(price(close))
                except (ValueError, ArithmeticError):
                    continue
                db.execute("INSERT OR IGNORE INTO chart_history VALUES (?,?,?)", (symbol, day, value))
        if first_day not in history:
            warn(f"{symbol} 과거 차트에 {first_day} 종가가 없습니다")


def round_trips(fills):
    open_trades = {}
    closed = []
    for fill in reversed(fills):  # The report returns the fills newest first.
        key = fill["symbol"], fill["horizon"], fill["book"]
        if fill["delta"] > 0:
            open_trades[key] = fill
        elif key in open_trades:
            entry = open_trades.pop(key)
            cost = cents(entry["delta"] * Decimal(entry["fill"])) + entry["fee"]
            proceeds = cents(-fill["delta"] * Decimal(fill["fill"])) - fill["fee"]
            pnl = proceeds - cost
            closed.append({"entry": entry, "exit": fill, "pnl_cents": pnl,
                           "return_pct": float(100 * Decimal(pnl) / cost) if cost else None})
    return [*reversed(closed), *(
        {"entry": entry, "exit": None, "pnl_cents": None, "return_pct": None}
        for entry in sorted(open_trades.values(), key=lambda fill: fill["day"], reverse=True)
    )]


def evidence_outcomes(trips):
    groups = {}
    for trip in trips:
        if trip["entry_evidence"] is None or trip["return_pct"] is None:
            continue
        key = trip["entry"]["horizon"], trip["input_model"], trip["input_version"], trip["entry_evidence"]
        groups.setdefault(key, []).append(trip["return_pct"])
    return [
        (horizon, model, version, key, len(returns), sum(returns) / len(returns))
        for (horizon, model, version, key), returns in sorted(groups.items())
    ]


def report(db):
    benchmark = {r["day"]: r for r in db.execute("SELECT day,open,close FROM bars WHERE symbol=?", (BENCHMARK,))}
    portfolios = []
    for symbol, horizon, book in db.execute("SELECT DISTINCT symbol,horizon,book FROM marks ORDER BY 1,2,3"):
        peak, drawdown, traded = START_CENTS, 0, 0
        rows = db.execute(
            "SELECT * FROM marks WHERE symbol=? AND horizon=? AND book=? ORDER BY day",
            (symbol, horizon, book),
        ).fetchall()
        for row in rows:
            peak = max(peak, row["equity"])
            drawdown = min(drawdown, row["equity"] / peak - 1)
            if row["delta"]:
                traded += cents(abs(row["delta"]) * Decimal(row["fill"]))
        entry, exit_ = benchmark.get(rows[0]["day"]), benchmark.get(row["day"])
        market = None
        if entry and exit_:
            market = round(100 * float(Decimal(exit_["close"]) / Decimal(entry["open"]) - 1), 3)
        portfolios.append(
            {
                "symbol": symbol,
                "horizon": horizon,
                "book": book,
                "day": row["day"],
                "shares": row["shares"],
                "cash": row["cash"] / 100,
                "equity": row["equity"] / 100,
                "return_pct": round(100 * (row["equity"] / START_CENTS - 1), 3),
                "mdd_pct": round(100 * drawdown, 3),
                "traded_pct_initial": round(100 * traded / START_CENTS, 3),
                "benchmark_return_pct": market,
            }
        )
    executions = {}
    for mark_row in db.execute("""
        SELECT d.id, m.book, m.delta, m.shares, m.fill, m.fee
        FROM decisions d JOIN marks m ON m.symbol=d.symbol AND m.horizon=d.horizon AND m.day=d.trade_day
    """):
        executions[mark_row["id"], mark_row["book"]] = mark_row
    decisions = [dict(row) for row in db.execute("SELECT * FROM decisions ORDER BY decided_at DESC")]
    evidence_inputs = {}
    for row in db.execute("""
        SELECT e.decision_id,e.role,e.evidence_key,e.value_json,e.citation_rank
        FROM decision_evidence e JOIN decisions d ON d.id=e.decision_id
        ORDER BY e.decision_id,e.role,e.input_order
    """):
        roles = evidence_inputs.setdefault(row["decision_id"], {})
        roles.setdefault(row["role"], []).append(
            {"key": row["evidence_key"], "value": json.loads(row["value_json"]), "rank": row["citation_rank"]}
        )
    graded_views = views(db, BENCHMARK)
    outcomes = {v["id"]: v for v in graded_views if v["role"] == "baseline"}
    for item in decisions:
        outcome = outcomes[item["id"]]
        excess = outcome["excess"]
        item["outcome"] = {
            "target_day": outcome["target_day"],
            "excess_pct": float(100 * excess) if excess is not None else None,
        }
        item["snapshot"] = json.loads(item["snapshot"])
        item["execution"] = {}
        for book in BOOKS:
            mark_row = executions.get((item["id"], book))
            if mark_row is None:
                status = "pending"
            elif mark_row["delta"]:
                status = "filled"
            elif item[book] == "hold":
                status = "hold"
            elif item[book] == "sell":
                status = "no_position"
            elif mark_row["shares"]:
                status = "already_held"
            elif item["snapshot"].get("entry_limit", {}).get("entry_bps") == 0:
                status = "risk_blocked"
            else:
                status = "below_one_share"
            item["execution"][book] = {
                "status": status,
                "shares": mark_row["shares"] if mark_row else None,
                "quantity": mark_row["delta"] if mark_row else None,
                "price": mark_row["fill"] if mark_row else None,
                "fee_cents": mark_row["fee"] if mark_row else None,
            }
        item["opinions"] = json.loads(item["opinions"])
        item["evidence_inputs"] = evidence_inputs.get(item["id"], {})
    fills = [
        dict(row) for row in db.execute("""
            SELECT m.*, d.day AS decision_day, d.id AS decision_id
            FROM marks m
            LEFT JOIN decisions d ON d.symbol=m.symbol AND d.horizon=m.horizon AND d.trade_day=m.day
            WHERE m.delta!=0 ORDER BY m.day DESC,m.symbol,m.book
        """)
    ]
    trips = round_trips(fills)
    by_id = {item["id"]: item for item in decisions}
    for trip in trips:
        for side in ("entry", "exit"):
            fill = trip[side]
            item = by_id.get(fill["decision_id"]) if fill and fill["book"] == "agent" else None
            refs = item["evidence_inputs"].get("committee", []) if item else []
            trip[f"{side}_evidence"] = next((ref["key"] for ref in refs if ref["rank"] == 1), None)
            if side == "entry":
                trip["input_model"] = item["model"] if item else None
                trip["input_version"] = item["snapshot"].get("input_version") if item else None
    has_batches = db.execute("SELECT 1 FROM sqlite_master WHERE name='decision_batches' AND type='table'").fetchone()
    batch_row = db.execute("SELECT * FROM decision_batches ORDER BY started_at DESC LIMIT 1").fetchone() if has_batches else None
    batch = dict(batch_row) if batch_row else None
    if batch:
        batch["symbols"] = dict(db.execute("SELECT symbol,status FROM batch_symbols WHERE started_at=? ORDER BY symbol",
                                          (batch["started_at"],)).fetchall())
    return {
        "portfolios": portfolios,
        "decisions": decisions,
        "fills": fills,
        "round_trips": trips,
        "evidence_outcomes": evidence_outcomes(trips),
        "scorecard": score(graded_views),
        "control": halted(db),
        "benchmark": BENCHMARK,
        "mode": mode(db),
        "batch": batch,
    }
