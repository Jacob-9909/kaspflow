import os
import sys
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import index_history as ih


class TestIndexHistory(unittest.TestCase):
    def test_month_union_and_bad_snapshot(self):
        def members(prefix, n):
            return [{"Symbol": f"{prefix}{i}", "Name": f"{prefix} {i}"} for i in range(n)]
        # Both source lists contain the same first 100 symbols.
        with patch.object(ih.httpx, "get") as get:
            get.side_effect = [self.response(members("A", 100)), self.response(members("A", 500))]
            result = ih.fetch_month(date(2023, 7, 1))
            self.assertEqual(len(result), 500)
            self.assertEqual(result[0]["indices"], ["NASDAQ100", "SP500"])
            get.side_effect = [self.response(members("A", 2))]
            with self.assertRaises(ValueError):
                ih.fetch_month(date(2023, 7, 1))

    @staticmethod
    def response(data):
        import httpx
        return httpx.Response(200, json=data, request=httpx.Request("GET", "https://example.com"))

    @unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "PostgreSQL 실행 환경 필요")
    def test_persisted_month_is_reused(self):
        from db import DB
        db = DB(os.environ["TEST_DATABASE_URL"])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        db.init_schema()
        with db.pool.connection() as c:
            c.execute(ih.SCHEMA)
        month = date(2023, 8, 1)
        with db.pool.connection() as c:
            c.execute("DELETE FROM stock.index_membership_snapshot WHERE month=%s", (month,))
        members = [{"symbol":"AAPL","name":"Apple","indices":["NASDAQ100","SP500"]}]
        with patch.object(ih, "_db", return_value=db), patch.object(ih, "fetch_month", return_value=members) as fetch:
            self.assertEqual(ih.index_history(month)["members"], members)
            self.assertEqual(ih.index_history(month)["members"], members)
            fetch.assert_called_once_with(month)
