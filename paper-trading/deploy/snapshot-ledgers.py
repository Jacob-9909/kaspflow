#!/usr/bin/env python3
"""원본 SQLite DB를 읽기 전용으로 백업해 백엔드 전용 디렉터리에 공개한다."""
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path


def snapshot(root, destination):
    files = [root / "paper.db", root / "backtest.db", *sorted(root.glob("comparison*.db"))]
    if any(not path.is_file() for path in files):
        raise FileNotFoundError("기존 모의투자/백테스트 원장이 없습니다.")
    destination.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".snapshot-", dir=destination))
    stage.chmod(0o755)
    link = stage.with_suffix(".link")
    try:
        for path in files:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as source:
                source.execute("PRAGMA query_only=ON")
                source.execute("BEGIN")
                source.execute("SELECT count(*) FROM sqlite_schema").fetchone()
                with closing(sqlite3.connect(stage / path.name)) as target:
                    source.backup(target)
                    if target.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                        raise ValueError(f"{path.name}: SQLite 복원 파일 무결성 검사 실패")
        link.symlink_to(stage.name)
        os.replace(link, destination / "current")
    except BaseException:
        link.unlink(missing_ok=True)
        if (destination / "current").resolve() != stage.resolve():
            shutil.rmtree(stage)
        raise
    # PostgreSQL 동기화가 이전 세대를 읽고 있을 수 있어 일주일간 남긴다.
    cutoff = time.time() - 7 * 86400
    for old in destination.glob(".snapshot-*"):
        if old != stage and old.is_dir() and not old.is_symlink() and old.stat().st_mtime < cutoff:
            shutil.rmtree(old)


if __name__ == "__main__":
    root = Path(sys.argv[1]).resolve()
    snapshot(root, Path(os.environ.get("PAPER_LEGACY_DIR", root / "legacy-snapshots")))
