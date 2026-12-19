"""공개 월별 구성 종목 스냅샷과 데스크가 직접 관측한 일별 목록."""
from datetime import date
from hashlib import sha256
import json

import httpx
from fastapi import APIRouter, HTTPException, Query
from psycopg.types.json import Jsonb

import market

router = APIRouter()
SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.index_membership_snapshot (
    month date PRIMARY KEY,
    members jsonb NOT NULL,
    digest text NOT NULL,
    fetched_at timestamptz NOT NULL DEFAULT now()
);
"""
SOURCE = "https://yfiua.github.io/index-constituents"
START = date(2023, 7, 1)


def configure(db_getter):
    global _db
    _db = db_getter


def fetch_month(month):
    result = {}
    for index, code, low, high in (("NASDAQ100", "nasdaq100", 95, 110), ("SP500", "sp500", 495, 515)):
        url = f"{SOURCE}/{month:%Y/%m}/constituents-{code}.json"
        response = httpx.get(url, follow_redirects=True, timeout=10)
        response.raise_for_status()
        rows = response.json()
        if not isinstance(rows, list) or not low <= len(rows) <= high:
            raise ValueError("구성 종목 수가 예상 범위를 벗어났습니다.")
        seen = set()
        for row in rows:
            symbol = market.clean_symbol(row["Symbol"].replace(".", "-"))
            if symbol in seen:
                raise ValueError("구성 종목에 중복이 있습니다.")
            seen.add(symbol)
            item = result.setdefault(symbol, {"symbol": symbol, "name": row.get("Name", symbol), "indices": []})
            item["indices"].append(index)
    return sorted(result.values(), key=lambda row: row["symbol"])


@router.get("/index-history")
def index_history(month: date = Query(...)):
    if month.day != 1 or not START <= month <= date.today().replace(day=1):
        raise HTTPException(422, "2023년 7월부터 현재까지의 월 첫날을 지정하세요.")
    db = _db()
    with db.pool.connection() as c:
        stored = c.execute("SELECT members,digest,fetched_at FROM stock.index_membership_snapshot WHERE month=%s", (month,)).fetchone()
    if not stored:
        try:
            members = fetch_month(month)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(503, "해당 월의 공개 구성 종목 스냅샷을 확보하지 못했습니다.") from exc
        digest = sha256(json.dumps(members, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        with db.pool.connection() as c:
            c.execute("INSERT INTO stock.index_membership_snapshot(month,members,digest) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                      (month, Jsonb(members), digest))
            stored = c.execute("SELECT members,digest,fetched_at FROM stock.index_membership_snapshot WHERE month=%s", (month,)).fetchone()
    members, digest, fetched_at = stored
    return {"month": month, "members": members, "digest": digest, "fetched_at": fetched_at,
            "source": SOURCE, "resolution": "monthly"}


@router.get("/index-history/observed")
def observed(day: date):
    with _db().pool.connection() as c:
        row = c.execute("SELECT result,updated_at FROM stock.desk_scan WHERE day=%s", (day,)).fetchone()
    if not row or not row[0]["total"] or len(row[0]["rows"]) != row[0]["total"]:
        raise HTTPException(404, "해당 거래일의 완료된 종목 검색 기록이 없습니다.")
    result, updated = row
    members = [{"symbol": r["symbol"], "name": r["symbol"], "indices": r["indices"]}
               for r in result["rows"] if r["indices"]]
    return {"day": day, "members": sorted(members, key=lambda r:r["symbol"]), "observed_at": updated,
            "source": "Kaspflow 지수 검색", "resolution": "observed"}
