import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import scanner as s


class TestScanner(unittest.TestCase):
    def test_early_close_and_holiday(self):
        self.assertEqual(str(s.last_session(pd.Timestamp('2026-11-27 18:14Z'))), '2026-11-25')
        self.assertEqual(str(s.last_session(pd.Timestamp('2026-11-27 18:15Z'))), '2026-11-27')
        self.assertIsNone(s.expected(pd.Timestamp('2026-11-26 16:00Z')))
        self.assertIsNone(s.expected(pd.Timestamp('2026-11-27 18:05Z')))
        self.assertEqual(s.expected(pd.Timestamp('2026-11-27 18:02Z')), pd.Timestamp('2026-11-27 18:00Z'))

    def test_crossing_requires_two_consecutive_completed_bars(self):
        end = pd.Timestamp('2026-12-17 15:00Z')
        df = pd.DataFrame({'Close': [99, 101, 98]}, index=[end-s.STEP, end, end+s.STEP])
        self.assertEqual(s.crossing(df, end, 100), 'up')
        self.assertEqual(s.crossing(df, end+s.STEP, 100), 'down')
        self.assertIsNone(s.crossing(df, end, 110))
        self.assertIsNone(s.crossing(df, end+2*s.STEP, 100))
        self.assertIsNone(s.crossing(df.drop(end), end+s.STEP, 100))

    def test_rebase_cache_on_dividend_or_split(self):
        idx = pd.date_range('2026-12-14', periods=3)
        old = pd.DataFrame([[10,11,9,10,20]]*2, columns=s.OHLCV,index=idx[:2])
        new = pd.DataFrame([[5,6,4,5,40]]*2, columns=s.OHLCV,index=idx[1:])
        merged = s.merge(old, new, split=2)
        self.assertEqual(list(merged.Close), [5,5,5])
        self.assertEqual(list(merged.Volume), [40,40,40])

    def test_scan_resumes_without_repeating_a_finished_day(self):
        now = pd.Timestamp('2026-11-27 18:20Z')
        last = dict(date='2026-11-27', rows=[{}], total=2, missing=0, error=None, attempts=1)
        with patch.object(s, '_load', return_value=(last, now)):
            self.assertTrue(s._due(None, now))
            last['rows'].append({})
            self.assertFalse(s._due(None, now))
            last['missing'] = 1
            self.assertFalse(s._due(None, now))
            self.assertTrue(s._due(None, now + 3 * s.STEP))

    def test_stale_or_incomplete_daily_data_cannot_trigger_a_signal(self):
        day = pd.Timestamp('2026-11-27').date()
        index = s.CALENDAR.sessions_in_range('2025-11-01', day)
        df = pd.DataFrame({'Close': 10.0}, index=index)
        for missing, status in [(-1, '누락'), (-5, '자료 부족')]:
            with patch.object(s, 'history', return_value=df.drop(index[missing])):
                result = s._inspect(None, day, {'symbol': 'TEST', 'held': True}, ['이전 전략'])
                self.assertEqual(result['status'], status)
                self.assertEqual(result['exited'], [])

    def test_daily_transition(self):
        self.assertEqual(s.changes(['a'], None, True), ('첫 관측', [], []))
        self.assertEqual(s.changes(['b'], ['a'], True), ('청산 검토', ['b'], ['a']))
        self.assertEqual(s.changes([], ['a'], False), ('조건 해제', [], ['a']))

    def test_missing_fundamental_does_not_clear_active_strategy(self):
        day = pd.Timestamp('2026-11-27').date()
        df = pd.DataFrame({'Close': 10.0}, index=s.CALENDAR.sessions_in_range('2025-11-01', day))
        with patch.object(s, 'history', return_value=df), patch.object(
                s, '_evaluate', return_value=(['가격 전략'], ['재무 전략']), create=True):
            result = s._inspect(None, day, {'symbol': 'TEST', 'held': True}, ['재무 전략'])
        self.assertEqual(result['active'], ['가격 전략', '재무 전략'])
        self.assertEqual(result['exited'], [])
        self.assertEqual(result['missing_fundamentals'], ['재무 전략'])

    def test_minute_validation_excludes_after_hours_and_bad_prices(self):
        index = pd.to_datetime(['2026-11-27 14:30Z', '2026-11-27 14:35Z',
                                '2026-11-27 17:55Z', '2026-11-27 18:00Z',
                                '2026-11-27 18:05Z', '2026-11-28 15:00Z'])
        df = pd.DataFrame([[100, 101, 99, 100, 10]] * len(index), index=index, columns=s.OHLCV)
        df.loc[index[2], 'High'] = 90
        actual = s.clean_minutes(df, pd.Timestamp('2026-11-29 00:00Z'))
        self.assertEqual(list(actual.index), [index[1], index[3]])


@unittest.skipUnless(os.getenv('TEST_DATABASE_URL'), 'TEST_DATABASE_URL 이 없어 건너뜀')
class TestMonitor(unittest.TestCase):
    def test_backfill_inserts_old_gap_without_alert(self):
        from db import DB
        db = DB(os.environ['TEST_DATABASE_URL'])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        db.init_schema()
        index = pd.date_range('2026-12-17 15:00Z', periods=3, freq=s.STEP)
        df = pd.DataFrame([[99,101,98,100,10]]*3, columns=s.OHLCV,index=index)
        with db.pool.connection() as c, c.transaction(force_rollback=True):
            c.execute(s.SCHEMA)
            s.record(c, 'ZZGAP', df.iloc[[0, 2]], None)
            s.store_minutes(c, 'ZZGAP', df)
            s.store_minutes(c, 'ZZGAP', df)
            self.assertEqual(c.execute("SELECT count(*) FROM stock.desk_bar WHERE symbol='ZZGAP'").fetchone()[0], 3)
            self.assertEqual(c.execute("SELECT count(*) FROM stock.desk_alert WHERE symbol='ZZGAP'").fetchone()[0], 0)

    def test_same_bar_only_once(self):
        from db import DB
        db = DB(os.environ['TEST_DATABASE_URL'])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        db.init_schema()
        end = pd.Timestamp('2026-12-17 15:00Z')
        df = pd.DataFrame([[99]*5,[101]*5], columns=s.OHLCV,index=[end-s.STEP,end])
        with db.pool.connection() as c, c.transaction(force_rollback=True):
            c.execute(s.SCHEMA)
            c.execute("INSERT INTO stock.desk_plan(symbol,price,version,updated_at) VALUES ('ZZTEST',100,'v1',%s)", (end-2*s.STEP,))
            with patch.object(s,'_push_url',return_value=None):
                for _ in range(2):
                    s.record(c,'ZZTEST',df,end)
            rows = c.execute("SELECT direction FROM stock.desk_alert WHERE symbol='ZZTEST'").fetchall()
            self.assertEqual(rows, [('up',)])

    def test_plan_crosses_entry_and_target_in_same_bar(self):
        from db import DB
        db = DB(os.environ['TEST_DATABASE_URL'])
        db.pool.open(wait=True)
        self.addCleanup(db.close)
        db.init_schema()
        end = pd.Timestamp('2026-12-17 15:00Z')
        df = pd.DataFrame([[99]*5,[111]*5], columns=s.OHLCV,index=[end-s.STEP,end])
        with db.pool.connection() as c, c.transaction(force_rollback=True):
            c.execute(s.SCHEMA)
            c.execute("INSERT INTO stock.desk_plan(symbol,price,version,updated_at,stop,target) VALUES ('ZZPLAN',100,'v2',%s,90,110)", (end-2*s.STEP,))
            with patch.object(s,'_push_url',return_value=None):
                s.record(c,'ZZPLAN',df,end)
                s.record(c,'ZZPLAN',df,end)
            rows = c.execute("SELECT level,direction FROM stock.desk_alert WHERE symbol='ZZPLAN' ORDER BY level").fetchall()
            self.assertEqual(rows, [(100,'up'),(110,'up')])
