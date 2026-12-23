import argparse
import fcntl
import json
import os
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zoneinfo import ZoneInfo

from .agents import PROVIDERS, REVIEW_SCHEMA, SCHEMA, deliberate, llm_call, llm_config
from .dashboard import export, serve
from .demo import AT, demo, example
from .ledger import (
    connect,
    ensure_running,
    halt,
    mark_replay,
    refresh_chart_history,
    market_bars,
    mode,
    record,
    report,
    resettle,
    resume,
    settle,
)
from .replay import compare_replays, replay
from .source import MARKET, fetch, snapshot, utcnow

ENV_NAMES = {key for _, key, _ in PROVIDERS.values()} | {
    "PAPER_PROVIDER", "PAPER_MODEL", "PAPER_MAX_TOKENS", "PAPER_DAILY_TOKENS", "PAPER_TIMEOUT_S",
}


def load_env_file():
    """Fill unset LLM settings from the repository's .env. Exported values win."""
    env_file = Path(__file__).resolve().parents[1] / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        name, sep, value = line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        if sep and name in ENV_NAMES and not os.getenv(name):
            os.environ[name] = value.strip().strip("\"'")


@contextmanager
def decision_lock(path):
    with open(str(path) + ".lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


TRANSIENT_HTTP_CODES = {408, 429, 500, 502, 503, 504}


def _get_json(url, timeout=30, retries=2):
    for attempt in range(retries + 1):
        try:
            with urlopen(url, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code in TRANSIENT_HTTP_CODES and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except (URLError, TimeoutError):
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            raise


def watchlist(base):
    return [item["symbol"] for item in _get_json(f"{base.rstrip('/')}/watchlist")["items"]]


class MissingAnalysis(ValueError):
    pass


def latest_run(base, symbol):
    query = urlencode({"symbol": symbol.upper(), "limit": 1})
    runs = _get_json(f"{base.rstrip('/')}/runs?{query}")["runs"]
    if not runs:
        raise MissingAnalysis("분석 기록이 없습니다")
    return fetch(base, runs[0]["id"])


def decide_watchlist(db, base, label, ask, clock=utcnow):
    now = clock()
    session = MARKET.date_to_session(now.astimezone(ZoneInfo("America/New_York")).date(), direction="previous")
    if MARKET.session_close(session) > now:
        session = MARKET.previous_session(session)
    target = str(session.date())
    started = now.isoformat()
    with db:
        db.execute("INSERT INTO decision_batches(started_at,day) VALUES (?,?)", (started, target))
    try:
        symbols = list(dict.fromkeys(watchlist(base)))
    except (ValueError, KeyError, TypeError, OSError):
        with db:
            db.execute("UPDATE decision_batches SET finished=1,source_error=1 WHERE started_at=?", (started,))
        raise
    with db:
        db.executemany("INSERT INTO batch_symbols VALUES (?,?,'waiting')", ((started, symbol) for symbol in symbols))
    failed = []
    for symbol in symbols:
        try:
            run = latest_run(base, symbol)
            if run["symbol"] != symbol:
                raise ValueError("관심 종목과 분석 종목이 다릅니다")
            if run["quote"]["as_of"] < target:
                raise MissingAnalysis(f"{target} 확정 분석이 없습니다")
            before = db.total_changes
            decision_id = record(db, run, label, ask, clock)
            status = "recorded" if db.total_changes > before else "reused"
            print(f"{symbol} {decision_id}", flush=True)
        except (ValueError, KeyError, TypeError, OSError) as exc:
            status = "missing" if isinstance(exc, MissingAnalysis) else "failed"
            failed.append(symbol)
            print(f"{symbol} 건너뜀 · {exc}", file=sys.stderr, flush=True)
        with db:
            db.execute("UPDATE batch_symbols SET status=? WHERE started_at=? AND symbol=?", (status, started, symbol))
    with db:
        db.execute("UPDATE decision_batches SET finished=1 WHERE started_at=?", (started,))
    if failed:
        raise ValueError(f"{len(symbols)}개 중 {len(failed)}개 실패: {', '.join(failed)}")


def main():
    parser = argparse.ArgumentParser(description="미국 주식 판단 기록 및 로컬 모의매매")
    parser.add_argument("--db", type=Path)
    commands = parser.add_subparsers(dest="cmd", required=True)
    decide = commands.add_parser("decide")
    sources = decide.add_mutually_exclusive_group(required=True)
    sources.add_argument("--file", type=Path)
    sources.add_argument("--run-id")
    sources.add_argument("--symbol", help="종목의 가장 최근 kaspflow 판단 가져오기")
    sources.add_argument("--watchlist", action="store_true", help="kaspflow 관심 종목마다 가장 최근 판단 가져오기")
    decide.add_argument("--base", default=os.getenv("KASPFLOW_URL", "http://localhost:8501/api"))
    backtest = commands.add_parser("backtest", help="저장된 kaspflow 분석을 에이전트로 재생해 별도 원장에 기록")
    backtest.add_argument("--symbol", action="append", help="종목(반복 가능). 없으면 kaspflow 관심 종목")
    backtest.add_argument("--workers", type=int, default=2, help="동시에 재생할 종목 수")
    backtest.add_argument("--input-policy", choices=("core", "full"), default="core", help="판단에 전달할 입력 범위")
    backtest.add_argument("--base", default=os.getenv("KASPFLOW_URL", "http://localhost:8501/api"))
    commands.add_parser("check-llm", aliases=["check-openai"], help="가상 입력으로 세 역할의 실제 API 응답 검증")
    commands.add_parser("settle")
    commands.add_parser("halt", help="판단 기록과 정산 정지").add_argument("--reason", required=True)
    commands.add_parser("resume", help="정지 해제")
    commands.add_parser("report")
    commands.add_parser("demo")
    commands.add_parser("serve").add_argument("--port", type=int, default=8787)
    export_cmd = commands.add_parser("export", help="대시보드를 정적 HTML로 저장")
    export_cmd.add_argument("--out", type=Path, default=Path("site"))
    export_cmd.add_argument("--base", default="", help="사이트 안의 경로. 예: /backtest")
    export_cmd.add_argument("--nav", action="store_true", help="운영 원장과 재생 백테스트 사이 링크 표시")
    export_cmd.add_argument("--history", action="store_true", help="첫 판단 이전 주가를 받아 차트에 추가")
    export_cmd.add_argument("--compare", nargs=2, type=Path, metavar=("FULL_DB", "CORE_DB"))
    args = parser.parse_args()
    path = args.db or Path({"demo": "demo.db", "backtest": "backtest.db"}.get(args.cmd, "paper.db"))
    db = connect(path)
    try:
        if args.cmd == "serve":
            return serve(db, args.port)
        if args.cmd == "export":
            if args.history:
                with decision_lock(path):
                    refresh_chart_history(db, market_bars, lambda message: print(message, file=sys.stderr))
            comparison = compare_replays(args.compare) if args.compare else None
            print(f"{args.out}: {export(db, args.out, utcnow(), args.base, args.nav, comparison)}쪽 저장")
            return
        if args.cmd == "report":
            print(json.dumps(report(db), ensure_ascii=False, indent=2))
            return
        if args.cmd in ("halt", "resume"):
            with decision_lock(path):
                if args.cmd == "halt":
                    halt(db, args.reason)
                else:
                    resume(db)
            print(f"{path}: {'정지' if args.cmd == 'halt' else '재개'}")
            return
        if args.cmd in ("check-llm", "check-openai", "decide", "backtest"):
            load_env_file()
            provider, model = llm_config()
            label = model if provider == "openai" else f"{provider}:{model}"

            def ask(role, system, payload):
                return llm_call(db, provider, model, system, payload,
                                schema=REVIEW_SCHEMA if role == "verification" else SCHEMA)

        if args.cmd in ("check-llm", "check-openai"):
            opinions = deliberate(snapshot(example(), AT), ask)
            print(f"{label} · {', '.join(opinions)} · 반론·최종 검증 포함 구조화 응답 및 근거 검증 완료")
            return
        with decision_lock(path):
            ensure_running(db)
            is_demo = db.execute("SELECT 1 FROM decisions WHERE model='demo-script' LIMIT 1").fetchone()
            if args.cmd == "demo":
                if db.execute("SELECT 1 FROM decisions WHERE model!='demo-script' LIMIT 1").fetchone():
                    raise ValueError("데모 전용 DB를 사용하세요")
                demo(db)
                print(f"{path}: DEMO 매수 및 기준 원장 관망 기록 완료")
            elif is_demo:
                raise ValueError("데모와 운영 원장은 별도 DB를 사용하세요")
            elif args.cmd == "backtest":
                mark_replay(db)
                symbols = [s.upper() for s in args.symbol or []] or watchlist(args.base)

                def ask_with(conn):
                    return lambda role, system, payload: llm_call(
                        conn, provider, model, system, payload,
                        schema=REVIEW_SCHEMA if role == "verification" else SCHEMA,
                    )

                def log(line):
                    print(line, file=sys.stderr, flush=True)

                for symbol, recorded, reused, skipped in replay(
                    path, args.base, symbols, label, ask_with, log, args.workers, input_policy=args.input_policy
                ):
                    print(f"{symbol} 신규 {recorded} · 재사용 {reused} · 실패 {skipped}", flush=True)
                print(f"평가 완료 {resettle(db, utcnow(), market_bars)} 종목·기간·거래일")
            elif mode(db) == "replay" and args.cmd == "decide":
                raise ValueError("재생 백테스트 원장에는 운영 판단을 기록하지 않습니다")
            elif args.cmd == "settle":
                print(f"평가 완료 {settle(db, utcnow(), market_bars)} 종목·기간·거래일")
            elif args.watchlist:
                decide_watchlist(db, args.base, label, ask, utcnow)
            else:
                if args.file:
                    run = json.loads(args.file.read_text())
                elif args.symbol:
                    run = latest_run(args.base, args.symbol)
                else:
                    run = fetch(args.base, args.run_id)
                print(record(db, run, label, ask))
    finally:
        db.close()


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError) as exc:
        sys.exit(f"실행 중단 · {exc}")
