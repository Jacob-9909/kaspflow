"""기존 SQLite 모의투자 원장의 읽기 전용 PostgreSQL 보존 및 조회."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import math
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

router = APIRouter()
log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS stock.legacy_paper_snapshot (
    source text NOT NULL,
    snapshot_hash text NOT NULL,
    schema_hash text NOT NULL,
    manifest text NOT NULL,
    archive bytea NOT NULL,
    archive_hash text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (source, snapshot_hash)
);
CREATE TABLE IF NOT EXISTS stock.legacy_paper_source (
    source text PRIMARY KEY,
    snapshot_hash text NOT NULL,
    imported_at timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (source, snapshot_hash) REFERENCES stock.legacy_paper_snapshot
);
CREATE TABLE IF NOT EXISTS stock.legacy_paper_row (
    source text NOT NULL REFERENCES stock.legacy_paper_source,
    table_name text NOT NULL,
    row_key text NOT NULL,
    row_hash text NOT NULL,
    data text NOT NULL,
    symbol text,
    horizon text,
    PRIMARY KEY (source, table_name, row_key)
);
CREATE INDEX IF NOT EXISTS legacy_paper_symbols ON stock.legacy_paper_row (source, table_name, symbol, horizon);
"""


def configure(db_getter):
    global _db
    _db = db_getter


def _json(value):
    return json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _hash(value):
    return hashlib.sha256(value.encode("utf-8") if isinstance(value, str) else value).hexdigest()


def _cell(value):
    if isinstance(value, bytes):
        return {"blob": base64.b64encode(value).decode("ascii")}
    if isinstance(value, float) and not math.isfinite(value):
        return {"real": value.hex()}
    return value


def _quote(identifier):
    return '"' + identifier.replace('"', '""') + '"'


def _read(path):
    return sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)


def _table_hash(records):
    return _hash(_json(sorted((key, digest) for key, digest, _ in records)))


def _inspect(path):
    """하나의 SQLite read transaction 안에서 스키마와 모든 테이블을 순회한다."""
    tables, rows = [], {}
    with closing(_read(path)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        objects = db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name").fetchall()
        schema = dict(objects=objects, tables=[], pragmas={
            key: db.execute(f"PRAGMA {key}").fetchone()[0]
            for key in ("application_id", "user_version", "encoding")
        })
        for kind, name, _, _ in objects:
            if kind != "table":
                continue
            info = db.execute("SELECT * FROM pragma_table_xinfo(?) ORDER BY cid", (name,)).fetchall()
            columns = [column[1] for column in info]
            primary = [column[1] for column in sorted(info, key=lambda column: column[5]) if column[5]]
            schema["tables"].append(dict(name=name, info=info))
            # rowid는 기본 키가 없거나 NULL인 SQLite 레코드의 검증에 쓴다.
            alias = next((s for s in ("rowid", "_rowid_", "oid") if s not in {c.lower() for c in columns}), None)
            fields = ",".join(map(_quote, columns))
            rowid = False
            if alias:
                try:
                    db.execute(f"SELECT {alias} FROM {_quote(name)} LIMIT 0")
                    rowid = True
                except sqlite3.OperationalError:
                    pass  # WITHOUT ROWID 테이블
            query = f"SELECT {alias + ',' if rowid else ''}{fields} FROM {_quote(name)}"
            records, seen = [], {}
            for record in db.execute(query):
                data = dict(zip(columns, map(_cell, record[1:] if rowid else record)))
                payload = _json(data)
                digest = _hash(payload)
                if primary and all(data[column] is not None for column in primary):
                    key = _json({"pk": [data[column] for column in primary]})
                elif rowid:
                    key = _json({"rowid": record[0]})
                else:
                    occurrence = seen.get(digest, 0)
                    seen[digest] = occurrence + 1
                    key = _json({"hash": digest, "occurrence": occurrence})
                records.append((key, digest, payload))
            rows[name] = records
            tables.append(dict(name=name, columns=columns, row_count=len(records), rows_hash=_table_hash(records)))
    schema_hash = _hash(_json(schema))
    manifest = dict(schema=schema, schema_hash=schema_hash, tables=tables,
                    row_count=sum(t["row_count"] for t in tables))
    manifest["snapshot_hash"] = _hash(_json(manifest))
    return manifest, rows


def read_snapshot(path):
    """활성 WAL의 내용도 포함한 독립 복원 파일을 만들고 검증한다."""
    with TemporaryDirectory() as directory:
        target = Path(directory) / "snapshot.db"
        with closing(_read(path)) as source, closing(sqlite3.connect(target)) as dest:
            source.execute("PRAGMA query_only=ON")
            source.execute("BEGIN")
            source.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            source.backup(dest)
            if dest.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                raise ValueError("SQLite 복원 파일 무결성 검사 실패")
        manifest, rows = _inspect(target)
        return manifest, rows, target.read_bytes()


def _paths(directory):
    path = Path(directory).resolve(strict=True)
    files = [path / "paper.db", path / "backtest.db", *sorted(path.glob("comparison*.db"))]
    if any(not p.is_file() for p in files):
        raise FileNotFoundError("기존 모의투자/백테스트 스냅샷이 없습니다.")
    return files


def _verify_rows(c, source, manifest):
    records = {}
    for table, key, digest, payload, symbol, horizon in c.execute(
        """SELECT table_name,row_key,row_hash,data,symbol,horizon FROM stock.legacy_paper_row
        WHERE source=%s""", (source,)
    ):
        try:
            data = json.loads(payload)
        except ValueError:
            return False
        if (not isinstance(data, dict) or digest != _hash(payload)
                or symbol != _filter_value(data, "symbol") or horizon != _filter_value(data, "horizon")):
            return False
        records.setdefault(table, []).append((key, digest, payload))
    for table in manifest["tables"]:
        rows = records.pop(table["name"], [])
        if len(rows) != table["row_count"] or _table_hash(rows) != table["rows_hash"]:
            return False
    return not records


def _filter_value(data, column):
    value = data.get(column)
    return value if isinstance(value, str) and "\x00" not in value else None


def _save(c, source, manifest, rows, archive):
    digest = manifest["snapshot_hash"]
    c.execute("""INSERT INTO stock.legacy_paper_snapshot
        (source,snapshot_hash,schema_hash,manifest,archive,archive_hash)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
        (source, digest, manifest["schema_hash"], _json(manifest), archive, _hash(archive)))
    stored_manifest, stored_archive, archive_hash, schema_hash = c.execute(
        """SELECT manifest,archive,archive_hash,schema_hash FROM stock.legacy_paper_snapshot
        WHERE source=%s AND snapshot_hash=%s""", (source, digest)).fetchone()
    if (stored_manifest != _json(manifest) or _hash(stored_archive) != archive_hash
            or schema_hash != manifest["schema_hash"]):
        raise ValueError("이전 PostgreSQL 보존본 검증 실패")
    current = c.execute("SELECT snapshot_hash FROM stock.legacy_paper_source WHERE source=%s", (source,)).fetchone()
    if current and current[0] == digest and _verify_rows(c, source, manifest):
        return False
    c.execute("""INSERT INTO stock.legacy_paper_source (source,snapshot_hash)
        VALUES (%s,%s) ON CONFLICT (source) DO UPDATE
        SET snapshot_hash=EXCLUDED.snapshot_hash,imported_at=now()""", (source, digest))
    c.execute("DELETE FROM stock.legacy_paper_row WHERE source=%s", (source,))
    with c.cursor() as cursor:
        for table, records in rows.items():
            params = []
            for key, row_hash, payload in records:
                data = json.loads(payload)
                params.append((source, table, key, row_hash, payload,
                               _filter_value(data, "symbol"), _filter_value(data, "horizon")))
            cursor.executemany("""INSERT INTO stock.legacy_paper_row
                (source,table_name,row_key,row_hash,data,symbol,horizon)
                VALUES (%s,%s,%s,%s,%s,%s,%s)""", params)
    if not _verify_rows(c, source, manifest):
        raise ValueError("PostgreSQL 레코드 이관 검증 실패")
    return True


def sync(db, directory):
    """한 번에 최신 원장 세트를 반영한다. 동일 세트 재실행은 중복 없이 끝난다."""
    changed = []
    with db.pool.connection() as c, c.transaction():
        c.execute("LOCK TABLE stock.legacy_paper_source IN SHARE ROW EXCLUSIVE MODE")
        for path in _paths(directory):
            manifest, rows, archive = read_snapshot(path)
            if _save(c, path.name, manifest, rows, archive):
                changed.append(path.name)
    return changed


async def loop():
    directory = os.environ.get("LEGACY_PAPER_DIR")
    if not directory:
        return
    last = None
    while True:
        try:
            generation = Path(directory).resolve(strict=True)
            if generation != last:
                changed = await asyncio.to_thread(sync, _db(), directory)
                last = generation
                if changed:
                    log.info("기존 모의 원장 PostgreSQL 동기화: %s", ", ".join(changed))
        except Exception:
            log.exception("기존 모의 원장 동기화 실패")
        await asyncio.sleep(300)


def _current(c, source):
    current = c.execute("""SELECT s.manifest,s.archive_hash,r.imported_at
        FROM stock.legacy_paper_source r JOIN stock.legacy_paper_snapshot s USING (source,snapshot_hash)
        WHERE r.source=%s""", (source,)).fetchone()
    if not current:
        raise HTTPException(404, "보존 원장을 찾을 수 없습니다.")
    return json.loads(current[0]), current[1], current[2]


@router.get("/legacy-paper")
def sources():
    with _db().pool.connection() as c:
        records = c.execute("""SELECT r.source,s.manifest,r.imported_at,s.archive_hash
            FROM stock.legacy_paper_source r JOIN stock.legacy_paper_snapshot s USING (source,snapshot_hash)
            ORDER BY r.source""").fetchall()
    return {"sources": [
        dict(source=source, imported_at=at, archive_hash=archive_hash,
             **{k: v for k, v in json.loads(manifest).items() if k != "schema"})
        for source, manifest, at, archive_hash in records
    ]}


@router.get("/legacy-paper/{source}/verify")
def verify(source: str):
    with _db().pool.connection() as c, c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        manifest, archive_hash, imported_at = _current(c, source)
        digest = manifest["snapshot_hash"]
        archive, schema_hash = c.execute("""SELECT archive,schema_hash FROM stock.legacy_paper_snapshot
            WHERE source=%s AND snapshot_hash=%s""", (source, digest)).fetchone()
        rows_match = _verify_rows(c, source, manifest)
    backup_matches = False
    if _hash(archive) == archive_hash and schema_hash == manifest["schema_hash"]:
        try:
            with TemporaryDirectory() as directory:
                path = Path(directory) / "restore.db"
                path.write_bytes(archive)
                restored, _, _ = read_snapshot(path)
                backup_matches = _json(restored) == _json(manifest)
        except (sqlite3.DatabaseError, ValueError):
            log.exception("보존 원장 복원 검증 실패: %s", source)
    source_matches = None
    directory = os.environ.get("LEGACY_PAPER_DIR")
    if directory:
        try:
            path = next((p for p in _paths(directory) if p.name == source), None)
            source_matches = bool(path and read_snapshot(path)[0]["snapshot_hash"] == digest)
        except (OSError, sqlite3.DatabaseError, ValueError):
            source_matches = False
            log.exception("SQLite 스냅샷 비교 실패: %s", source)
    return dict(source=source, snapshot_hash=digest, schema_hash=manifest["schema_hash"], imported_at=imported_at,
                row_count=manifest["row_count"], rows_match=rows_match, backup_matches=backup_matches,
                verified=rows_match and backup_matches, source_matches=source_matches)


@router.get("/legacy-paper/{source}/download")
def download(source: str, snapshot_hash: str | None = None):
    """최초 보존본과 이후 버전의 SQLite 복원 파일을 내려받는다."""
    with _db().pool.connection() as c:
        if snapshot_hash is None:
            manifest, _, _ = _current(c, source)
            snapshot_hash = manifest["snapshot_hash"]
        record = c.execute("""SELECT archive,archive_hash FROM stock.legacy_paper_snapshot
            WHERE source=%s AND snapshot_hash=%s""", (source, snapshot_hash)).fetchone()
    if not record:
        raise HTTPException(404, "보존 스냅샷을 찾을 수 없습니다.")
    archive, digest = record
    if _hash(archive) != digest:
        raise HTTPException(500, "보존 파일 해시가 일치하지 않습니다.")
    return Response(archive, media_type="application/octet-stream",
                    headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(source)})


@router.get("/legacy-paper/{source}/snapshots")
def snapshots(source: str):
    with _db().pool.connection() as c:
        manifest, _, _ = _current(c, source)
        versions = c.execute("""SELECT snapshot_hash,schema_hash,archive_hash,recorded_at
            FROM stock.legacy_paper_snapshot WHERE source=%s ORDER BY recorded_at DESC""", (source,)).fetchall()
    return {"source": source, "current": manifest["snapshot_hash"], "snapshots": [
        dict(snapshot_hash=digest, schema_hash=schema, archive_hash=archive, recorded_at=recorded)
        for digest, schema, archive, recorded in versions
    ]}


@router.get("/legacy-paper/{source}/{table}")
def table_rows(source: str, table: str, symbol: str | None = None, horizon: str | None = None,
               limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0)):
    with _db().pool.connection() as c, c.transaction():
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        manifest, _, _ = _current(c, source)
        info = next((t for t in manifest["tables"] if t["name"] == table), None)
        if not info:
            raise HTTPException(404, "보존 테이블을 찾을 수 없습니다.")
        where = "WHERE source=%s AND table_name=%s"
        params = [source, table]
        for column, value in (("symbol", symbol), ("horizon", horizon)):
            if value is not None:
                where += f" AND {column}=%s"
                params.append(value)
        total, = c.execute("SELECT count(*) FROM stock.legacy_paper_row " + where, params).fetchone()
        rows = c.execute("""SELECT row_key,row_hash,data FROM stock.legacy_paper_row """
                         + where + " ORDER BY row_key LIMIT %s OFFSET %s", (*params, limit, offset)).fetchall()
    return dict(source=source, table=table, snapshot_hash=manifest["snapshot_hash"], columns=info["columns"], total=total,
                rows=[dict(key=key, hash=digest, data=json.loads(data)) for key, digest, data in rows])
