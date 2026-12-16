"""Grade each role's view at its own horizon against the benchmark.

A view is entered at the next session's open, the price both books fill at,
and graded at the close of the session that sits the horizon's number of
sessions after the analysis day. The score is the symbol's price return
minus the benchmark's over the same window, so a buy call in a rising
market does not score for free. Buy and sell are directional; a hold is
counted but not graded for direction. An analyst with no evidence abstained
and is counted apart. A view whose closing bar is not stored yet is pending.
"""

import json
from decimal import Decimal

from .source import MARKET

HORIZON_DAYS = {"short": 21, "mid": 63, "long": 252}
SIGN = {"buy": 1, "hold": 0, "sell": -1}
ROLES = ("technical", "fundamental", "committee", "baseline")


def target_day(day, horizon):
    try:
        return str(MARKET.session_offset(day, HORIZON_DAYS[horizon]).date())
    except ValueError:  # Beyond the loaded calendar: not gradable yet.
        return None


def views(db, benchmark):
    bars = {(r["symbol"], r["day"]): r for r in db.execute("SELECT symbol,day,open,close FROM bars")}

    def move(symbol, entry, exit_):
        start, stop = bars.get((symbol, entry)), bars.get((symbol, exit_))
        if not start or not stop:
            return None
        return Decimal(stop["close"]) / Decimal(start["open"]) - 1

    graded = []
    for d in db.execute("SELECT id,symbol,horizon,day,trade_day,opinions,baseline FROM decisions ORDER BY day"):
        opinions = json.loads(d["opinions"])
        target = target_day(d["day"], d["horizon"])
        forward = market = None
        if target:
            forward = move(d["symbol"], d["trade_day"], target)
            market = move(benchmark, d["trade_day"], target)
        for role in ROLES:
            opinion = opinions.get(role) if role != "baseline" else {"action": d["baseline"], "evidence": [None]}
            if opinion is None:
                continue
            view = {"id": d["id"], "role": role, "horizon": d["horizon"], "action": opinion["action"],
                    "target_day": target, "status": "graded", "excess": None}
            if not opinion["evidence"]:
                view["status"] = "abstained"
            elif forward is None or market is None:
                view["status"] = "pending"
            else:
                view["excess"] = forward - market
            graded.append(view)
    return graded


def score(graded_views):
    groups = {}
    for view in graded_views:
        groups.setdefault((view["role"], view["horizon"]), []).append(view)
    rows = []
    for role in ROLES:
        for horizon, days in HORIZON_DAYS.items():
            items = groups.get((role, horizon))
            if not items:
                continue
            graded = [v for v in items if v["status"] == "graded"]
            directional = [(SIGN[v["action"]], v["excess"]) for v in graded if SIGN[v["action"]]]
            hits = [abs(e) for s, e in directional if e and (s > 0) == (e > 0)]
            misses = [abs(e) for s, e in directional if not e or (s > 0) != (e > 0)]
            slugging = None
            if hits and misses and sum(misses):
                slugging = float((sum(hits) / len(hits)) / (sum(misses) / len(misses)))
            rows.append({
                "role": role,
                "horizon": horizon,
                "horizon_days": days,
                "n_views": len(graded),
                "n_directional": len(directional),
                "n_abstained": sum(v["status"] == "abstained" for v in items),
                "n_pending": sum(v["status"] == "pending" for v in items),
                "hit_rate": len(hits) / len(directional) if directional else None,
                "slugging": slugging,
                "mean_excess_pct": (
                    round(float(100 * sum(s * e for s, e in directional) / len(directional)), 3)
                    if directional else None
                ),
            })
    return rows
