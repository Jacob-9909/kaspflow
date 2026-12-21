"""실제 사용자의 계좌와 무관한 원장 재생 및 정산 검증."""
import os
import sys
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pandas as pd
from fastapi import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import desk_ledger as ledger
from db import DB


def entry(kind, at="2026-01-02T10:00", **fields):
    return ledger.Entry(kind=kind, at=at, key=uuid4(), **fields)


def replay(*entries):
    return ledger._balance([dict(event=e.model_dump(mode="json")) for e in entries])


class Ledger(unittest.TestCase):
    def test_split_and_manual_fees(self):
        hold = entry("initial", symbol="AAPL", core=2, qty=5, price=100, version="v1")
        buy = entry("buy", symbol="AAPL", qty=1, price=110, fee=2, version="v1")
        sell = entry("sell", symbol="AAPL", qty=2, price=120, fee=1, version="v1")
        book = replay(hold, entry("deposit", price=120), buy, sell, entry("withdraw", price=7))
        self.assertEqual((book["cash"], book["realized"]), (240, 33))
        p, = book["positions"]
        self.assertEqual((p["core"], p["active"], p["avg"]), (2, 2, Decimal("101.5")))
        with self.assertRaises(HTTPException):
            replay(hold, sell, sell)
        with self.assertRaises(HTTPException):
            replay(hold, hold)
        with self.assertRaises(HTTPException):
            replay(hold, buy)

    def test_next_open_restart_and_no_retroactive_fill(self):
        df = pd.DataFrame({"Open": [80, 100, 110, 90], "Close": [100, 105, 99, 95]},
                          index=pd.bdate_range("2026-01-05", periods=4))
        start = datetime(2026, 1, 6, 11, tzinfo=ledger.NY)
        args = (df, [1, 1, 0, 1], start, Decimal(1000))
        marks = list(ledger._marks(*args))
        self.assertEqual([m["action"] for _, m in marks], [None, "buy", "sell"])
        self.assertEqual(marks[1][1]["qty"], 9)
        self.assertEqual(Decimal(marks[1][1]["fill"]), Decimal("110.055"))
        self.assertEqual(Decimal(marks[1][1]["equity"]), Decimal(marks[1][1]["benchmark"]))
        self.assertEqual(list(ledger._marks(*args, previous=marks[1])), marks[2:])
        self.assertEqual(list(ledger._marks(*args, previous=marks[-1])), [])

    def test_marks_handles_dividend_and_split(self):
        df = pd.DataFrame({
            "Open": [100, 100, 50],
            "Close": [100, 100, 50],
            "Dividends": [0.0, 0.0, 1.0],
            "Stock Splits": [0.0, 0.0, 2.0],
        }, index=pd.bdate_range("2026-01-05", periods=3))
        start = datetime(2026, 1, 5, 16, 30, tzinfo=ledger.NY)
        marks = list(ledger._marks(df, [1, 1, 1], start, Decimal(1000)))
        self.assertEqual(marks[1][1]["qty"], 9)  # 9 * 100.05 * 1.0005 < 1000
        # Day 3: 2:1 split -> 18 shares, plus $1/share dividend = $18 cash
        self.assertEqual(marks[2][1]["qty"], 18)
        self.assertEqual(marks[2][1]["hold"], 18)
        self.assertGreater(Decimal(marks[2][1]["cash"]), Decimal(marks[1][1]["cash"]))
        self.assertEqual(Decimal(marks[2][1]["equity"]), Decimal(marks[2][1]["benchmark"]))


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "테스트 PostgreSQL 필요")
class Storage(unittest.TestCase):
    def test_correction_rollback_and_retry(self):
        from unittest.mock import patch
        db = DB(os.environ["TEST_DATABASE_URL"])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        with db.pool.connection() as c:
            c.execute("CREATE SCHEMA IF NOT EXISTS stock")
            c.execute(ledger.SCHEMA)
        with patch.object(ledger, "_db", return_value=db, create=True):
            first = entry("deposit", price=100)
            i = ledger.record(first)["id"]
            self.assertEqual(ledger.record(first)["id"], i)
            j = ledger.record(entry("deposit", price=200, replaces=i))["id"]
            with self.assertRaises(HTTPException):
                ledger.record(entry("withdraw", price=999999999, replaces=j))
            with self.assertRaises(HTTPException):
                ledger.record(entry("deposit", price=110, replaces=i))
            with db.pool.connection() as c:
                self.assertIn(j, [row["id"] for row in ledger._rows(c)])
                self.assertIsNone(c.execute("SELECT id FROM stock.desk_entry WHERE reverses=%s", (j,)).fetchone())
                c.execute("DELETE FROM stock.desk_entry WHERE id IN (%s,%s) OR reverses=%s", (i, j, i))

    def test_settlement_and_journal_comparison(self):
        from unittest.mock import patch
        import research
        import scanner
        db = DB(os.environ["TEST_DATABASE_URL"])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        db.init_schema()
        symbol = "T" + uuid4().hex[:8].upper()
        version = "sma_cross"
        capital = 1000
        with db.pool.connection() as c:
            for module in (ledger, research, scanner):
                c.execute(module.SCHEMA)
        fixture = pd.DataFrame({"Open": [80, 100, 110, 90], "Close": [100, 105, 99, 95]},
                               index=pd.bdate_range("2026-01-05", periods=4))
        def cleanup():
            with db.pool.connection() as c:
                c.execute("DELETE FROM stock.desk_mark WHERE account IN (SELECT id FROM stock.desk_account WHERE symbol=%s)", (symbol,))
                c.execute("DELETE FROM stock.desk_account WHERE symbol=%s", (symbol,))
                c.execute("DELETE FROM stock.desk_entry WHERE event->>'note'=%s", (symbol,))
        self.addCleanup(cleanup)
        with (patch.object(ledger, "_db", return_value=db, create=True),
              patch.object(research, "verified", return_value={version}),
              patch.object(research, "signal", return_value=[1, 1, 0, 0]),
              patch.object(scanner, "last_session", return_value=fixture.index[-1].date()),
              patch.object(scanner, "history", return_value=fixture.drop(fixture.index[2])) as history):
            account = ledger.Account(symbol=symbol, version=version, capital=capital)
            i = ledger.register(account)["id"]
            with self.assertRaises(HTTPException):
                ledger.register(account)
            with db.pool.connection() as c:
                c.execute("UPDATE stock.desk_account SET started='2026-01-06 12:00-05' WHERE id=%s", (i,))
            with self.assertLogs(ledger.log, level="WARNING"):
                ledger.settle(db)
            info = next(a for a in ledger.accounts()["accounts"] if a["id"] == i)
            self.assertIn("누락", info["warning"])
            self.assertEqual(info["trades"], 0)
            history.return_value = fixture
            ledger.settle(db)
            ledger.settle(db)
            info = next(a for a in ledger.accounts()["accounts"] if a["id"] == i)
            self.assertIsNone(info["warning"])
            self.assertEqual(info["trades"], 2)
            ledger.record(entry("deposit", price=1000, note=symbol))
            ledger.record(entry("buy", at="2026-01-07T11:00", symbol=symbol, price=110, fee=1, qty=2, version=version, note=symbol))
            report = ledger.ledger()
            comparison = next(c for c in report["comparisons"] if c["symbol"] == symbol)
            self.assertEqual(comparison["actual"], -31)
            self.assertLess(comparison["paper"], comparison["hold"])
