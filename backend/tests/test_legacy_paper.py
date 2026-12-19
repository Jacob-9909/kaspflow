"""SQLite의 실제 스냅샷과 선택적 PostgreSQL 이관/복원 통합 테스트."""
import importlib.util
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from uuid import uuid4
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import legacy_paper as legacy
from db import DB

script = Path(__file__).resolve().parents[2] / "paper-trading/deploy/snapshot-ledgers.py"
spec = importlib.util.spec_from_file_location("snapshot_ledgers", script)
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)


class Fixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = self.root / "paper.db"
        with sqlite3.connect(self.source) as c:
            c.executescript("""
                PRAGMA user_version=7;
                CREATE TABLE decisions(id TEXT PRIMARY KEY,symbol TEXT,horizon TEXT,snapshot TEXT);
                CREATE TABLE marks(symbol TEXT,horizon TEXT,day TEXT,cash INTEGER,close TEXT,
                    PRIMARY KEY(symbol,horizon,day)) WITHOUT ROWID;
                CREATE TABLE usage(day TEXT,tokens INTEGER);
                CREATE TABLE "quoted label" ("a""b" BLOB, value REAL, note TEXT,
                    quantity INTEGER GENERATED ALWAYS AS (length(note)) STORED);
                CREATE INDEX cited ON decisions(symbol);
                CREATE VIEW view_decisions AS SELECT symbol FROM decisions;
            """)
            c.execute("INSERT INTO decisions VALUES (?,?,?,?)", ("a", "NVDA", "mid", '{"x": "한글"}'))
            c.execute("INSERT INTO marks VALUES (?,?,?,?,?)", ("NVDA", "mid", "2026-12-01", 900000, "130.005"))
            c.executemany("INSERT INTO usage VALUES (?,?)", [("day", 2), ("day", 2)])
            c.execute('INSERT INTO "quoted label" ("a""b",value,note) VALUES (?,?,?)',
                      (b"\x00\xff", float("inf"), "\x00"))
        for name in ("backtest.db", "comparison-core.db", "comparison-full.db"):
            (self.root / name).write_bytes(self.source.read_bytes())



class LegacySnapshot(Fixture):
    def test_read_only_snapshot_and_restore(self):
        original = self.source.read_bytes()
        manifest, rows, archive = legacy.read_snapshot(self.source)
        self.assertEqual(original, self.source.read_bytes())
        self.assertEqual(manifest["row_count"], 5)
        self.assertEqual(manifest["schema"]["pragmas"]["user_version"], 7)
        self.assertEqual(len({k for k, _, _ in rows["usage"]}), 2)
        self.assertEqual(json.loads(rows["marks"][0][0]), {"pk": ["NVDA", "mid", "2026-12-01"]})
        self.assertEqual(json.loads(rows["quoted label"][0][2]),
                         {'a"b': {"blob": "AP8="}, "value": {"real": "inf"}, "note": "\x00", "quantity": 0})
        restored = self.root / "restored.db"
        restored.write_bytes(archive)
        self.assertEqual(manifest, legacy.read_snapshot(restored)[0])
        self.assertEqual(manifest, legacy.read_snapshot(self.source)[0])

    def test_staging_reads_committed_wal_and_publishes_atomically(self):
        source = sqlite3.connect(self.source)
        self.addCleanup(source.close)
        source.execute("PRAGMA journal_mode=WAL")
        source.execute("INSERT INTO decisions VALUES ('b','PLTR','mid','{}')")
        source.commit()
        source.execute("INSERT INTO decisions VALUES ('c','AAPL','mid','{}')")
        destination = self.root / "snapshots"
        stage.snapshot(self.root, destination)
        old = (destination / "current").resolve()
        self.assertEqual({p.name for p in old.glob("*.db")},
                         {"paper.db", "backtest.db", "comparison-core.db", "comparison-full.db"})
        _, rows, _ = legacy.read_snapshot(old / "paper.db")
        self.assertEqual({json.loads(row[2])["symbol"] for row in rows["decisions"]}, {"NVDA", "PLTR"})
        source.commit()
        stage.snapshot(self.root, destination)
        self.assertNotEqual((destination / "current").resolve(), old)
        self.assertEqual(legacy.read_snapshot(destination / "current/paper.db")[0]["row_count"], 7)


@unittest.skipUnless(os.getenv("TEST_DATABASE_URL"), "테스트 PostgreSQL 필요")
class LegacyStorage(Fixture):
    def test_postgres_sync_retry_query_and_restore(self):
        db = DB(os.environ["TEST_DATABASE_URL"])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        with db.pool.connection() as c:
            c.execute("CREATE SCHEMA IF NOT EXISTS stock")
            c.execute(legacy.SCHEMA)

        # 테스트 이름을 격리해 같은 데이터베이스를 쓰는 다른 테스트 원장에 영향이 없도록 한다.
        prefix = uuid4().hex
        names = [f"{prefix}-{name}" for name in ("paper.db", "backtest.db", "comparison-core.db", "comparison-full.db")]
        paths = [self.root / name for name in names]
        for path in paths:
            path.write_bytes(self.source.read_bytes())
        self.source = paths[0]
        source = names[0]

        def cleanup():
            with db.pool.connection() as c:
                c.execute("DELETE FROM stock.legacy_paper_row WHERE source=ANY(%s)", (names,))
                c.execute("DELETE FROM stock.legacy_paper_source WHERE source=ANY(%s)", (names,))
                c.execute("DELETE FROM stock.legacy_paper_snapshot WHERE source=ANY(%s)", (names,))

        self.addCleanup(cleanup)
        with (patch.object(legacy, "_db", return_value=db, create=True), patch.object(legacy, "_paths", return_value=paths),
              patch.dict(os.environ, {"LEGACY_PAPER_DIR": str(self.root)})):
            self.assertEqual(len(legacy.sync(db, self.root)), 4)
            original = legacy.sources()["sources"]
            self.assertEqual(legacy.sync(db, self.root), [])
            self.assertEqual(legacy.sources()["sources"], original)
            with db.pool.connection() as c:
                c.execute("UPDATE stock.legacy_paper_row SET data='{}' WHERE source=%s AND table_name='decisions'", (source,))
            self.assertFalse(legacy.verify(source)["verified"])
            self.assertEqual(legacy.sync(db, self.root), [source])
            result = legacy.table_rows(source, "decisions", symbol="NVDA", limit=100, offset=0)
            self.assertEqual(result["total"], 1)
            self.assertEqual(result["rows"][0]["data"]["snapshot"], '{"x": "한글"}')
            result = legacy.verify(source)
            self.assertTrue(result["verified"])
            self.assertTrue(result["source_matches"])
            digest = result["snapshot_hash"]
            with sqlite3.connect(self.source) as c:
                c.execute("DELETE FROM decisions")
                c.execute("INSERT INTO decisions VALUES ('next','PLTR','mid','{}')")
            self.assertEqual(legacy.sync(db, self.root), [source])
            self.assertTrue(legacy.verify(source)["verified"])
            self.assertEqual(len(legacy.snapshots(source)["snapshots"]), 2)
            restored = self.root / "restore-old.db"
            restored.write_bytes(legacy.download(source, digest).body)
            self.assertEqual(legacy.read_snapshot(restored)[0]["snapshot_hash"], digest)

            # 오류가 생기면 한 세트 전체가 롤백된다.
            with sqlite3.connect(self.source) as c:
                c.execute("INSERT INTO usage VALUES ('new', 7)")
            paths[1].write_text("invalid SQLite")
            before = legacy.sources()["sources"]
            with self.assertRaises(sqlite3.DatabaseError):
                legacy.sync(db, self.root)
            self.assertEqual(legacy.sources()["sources"], before)


if __name__ == "__main__":
    unittest.main()
