"""Replay stored kaspflow analyses through the agents, as of each analysis time.

kaspflow keeps every post-close analysis with the inputs it had then, so a
replay sees no later data. Each run is judged as if the agents had answered
the moment the analysis finished (the decision clock is the run's own
as_of), which passes the same close-to-next-open window a live decision
must. Fills, costs and grading are the live ledger's, settled afterwards.
A replay ledger is its own database, marked by meta.mode = 'replay'.
"""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime
from urllib.parse import urlencode
from urllib.request import urlopen

from .ledger import INPUT_VERSION, connect, mode, record, report
from .source import fetch


def stored_runs(base, symbol):
    query = urlencode({"symbol": symbol, "limit": 200})
    with urlopen(f"{base.rstrip('/')}/runs?{query}", timeout=30) as response:
        items = json.load(response)["runs"]
    # Oldest first: when two analyses share a session, the first one is kept, as live.
    return [item["id"] for item in sorted(items, key=lambda item: item["created_at"])]


def replay_symbol(path, base, symbol, label, ask_with, log, load=fetch, list_runs=stored_runs, *, input_policy="core"):
    db = connect(path)
    recorded = reused = skipped = 0
    try:
        for run_id in list_runs(base, symbol):
            try:
                run = load(base, run_id)
                at = datetime.fromisoformat(run["as_of"])
                previous_changes = db.total_changes
                record(db, run, label, ask_with(db), lambda at=at: at, input_policy=input_policy)
                if db.total_changes > previous_changes:
                    recorded += 1
                else:
                    reused += 1
            except (ValueError, KeyError, TypeError, OSError) as exc:
                skipped += 1
                log(f"{symbol} {run_id} 건너뜀 · {exc}")
    finally:
        db.close()
    return symbol, recorded, reused, skipped


def replay(path, base, symbols, label, ask_with, log, workers=2, *, input_policy="core", **sources):
    with closing(connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        models = {row[0] for row in db.execute("SELECT DISTINCT model FROM decisions")}
        configured = db.execute("SELECT value FROM meta WHERE key='replay_model'").fetchone()
        if configured:
            models.add(configured[0])
        if models - {label}:
            raise ValueError("다른 모델의 재생 기록이 있습니다. 새 --db 경로를 지정하세요")
        if db.execute("""
            SELECT 1 FROM decisions
            WHERE json_extract(snapshot,'$.input_version') IS NOT ?
               OR coalesce(json_extract(snapshot,'$.input_policy'),'core') IS NOT ?
            LIMIT 1
        """, (INPUT_VERSION, input_policy)).fetchone():
            raise ValueError("다른 입력 방식 또는 버전의 재생 기록이 있습니다. 새 --db 경로를 지정하세요")
        db.execute("INSERT OR IGNORE INTO meta VALUES ('replay_model',?)", (label,))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        jobs = [pool.submit(replay_symbol, path, base, s, label, ask_with, log, input_policy=input_policy, **sources)
                for s in symbols]
        return [job.result() for job in jobs]


def compare_replays(paths):
    rows, reference = [], None
    for policy, path in zip(("full", "core"), paths, strict=True):
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            data = report(db)
            decisions = data["decisions"]
            if mode(db) != "replay" or not decisions or any(
                d["snapshot"].get("input_policy", "core") != policy for d in decisions
            ):
                raise ValueError("전체 입력과 핵심 입력을 재생한 원장을 순서대로 지정하세요")
            models = {d["model"] for d in decisions}
            if len(models) != 1:
                raise ValueError("비교 원장마다 모델이 하나여야 합니다")
            match = ({(d["id"], d["symbol"], d["day"], d["horizon"], d["model"],
                       d["snapshot"].get("input_version"), json.dumps(d["snapshot"].get("entry_limit"), sort_keys=True))
                      for d in decisions},
                     [tuple(row) for row in db.execute("SELECT * FROM bars ORDER BY symbol,day")],
                     [tuple(row) for row in db.execute("SELECT DISTINCT symbol,horizon,day FROM marks ORDER BY 1,2,3")])
            if reference is not None and match != reference:
                raise ValueError("두 원장의 모델, 분석 기록, 진입 한도, 정산 범위 또는 시세가 다릅니다")
            reference = match
            trips = [t for t in data["round_trips"] if t["entry"]["book"] == "agent"]
            returns = [t["return_pct"] for t in trips if t["return_pct"] is not None]
            tokens = db.execute("SELECT sum(tokens) FROM usage").fetchone()[0]
            drawdown = min((p["mdd_pct"] for p in data["portfolios"] if p["book"] == "agent"), default=None)
            rows.append((policy, len(decisions), len(returns), sum(t["exit"] is None for t in trips),
                         sum(returns) / len(returns) if returns else None,
                         drawdown,
                         tokens / len(decisions) if tokens is not None else None))
    days = sorted(d["day"] for d in decisions)
    return {"rows": rows, "symbols": sorted({d["symbol"] for d in decisions}), "model": next(iter(models)),
            "first": days[0], "last": days[-1],
            "settled_to": max((row[2] for row in reference[2]), default=None)}
