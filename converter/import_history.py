"""Record published data imports in the same transaction as the master features."""

import csv
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from osgeo import gdal


TABLE = "gpkgext_hmg_import_history"
CSV_COLUMNS = ("データ種別", "配布元", "対象地域", "公表年度", "元ファイル名", "取り込み日時", "履歴ID", "マスター")


def execute_sql(dataset, sql):
    gdal.ErrorReset()
    result = dataset.ExecuteSQL(sql)
    if gdal.GetLastErrorType() >= gdal.CE_Failure:
        raise ValueError(gdal.GetLastErrorMsg())
    return result


def _quote(value):
    if value is None:
        return "NULL"
    return "'" + str(value).replace("'", "''") + "'"


def _has_ids(path):
    return any(row[1].lower() == "hmg_source_id" for row in _read(path, f"PRAGMA table_info({TABLE})"))


def next_source_id(path):
    """Called under the master import lock. Legacy rows deliberately remain unlinked."""
    if not _has_ids(path):
        return 1
    return _read(path, f"SELECT COALESCE(MAX(hmg_source_id), 0) + 1 FROM {TABLE}")[0][0]


def record_import(dataset, hazard, item):
    execute_sql(dataset, f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            sha256 TEXT PRIMARY KEY, hazard TEXT NOT NULL, provider TEXT,
            region TEXT, year INTEGER, filename TEXT NOT NULL, imported_at TEXT NOT NULL
        )
    """)
    # First linked delivery, including on seven-column legacy history tables.
    if item.source_id == 1:
        fields = execute_sql(dataset, f"PRAGMA table_info({TABLE})")
        try:
            has_ids = any(row.GetField("name").lower() == "hmg_source_id" for row in fields)
        finally:
            dataset.ReleaseResultSet(fields)
        if not has_ids:
            execute_sql(dataset, f"ALTER TABLE {TABLE} ADD COLUMN hmg_source_id INTEGER")
        execute_sql(dataset, f"CREATE UNIQUE INDEX IF NOT EXISTS hmg_history_source ON {TABLE}(hmg_source_id)")
    values = (
        item.digest, hazard, item.provider, item.region, item.year, item.filename,
        datetime.now(timezone.utc).isoformat(timespec="seconds"), item.source_id,
    )
    columns = "sha256,hazard,provider,region,year,filename,imported_at,hmg_source_id"
    execute_sql(dataset, f"INSERT INTO {TABLE} ({columns}) VALUES ({', '.join(map(_quote, values))})")


def _read(path, query, parameters=()):
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as database:
        existence = database.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (TABLE,)
        ).fetchone()
        return database.execute(query, parameters).fetchall() if existence else []


def already_imported(path, digest):
    return bool(_read(path, f"SELECT 1 FROM {TABLE} WHERE sha256 = ?", (digest,)))


def import_history(directory):
    rows = []
    for path in sorted(Path(directory).glob("*.gpkg")):
        source_id = "hmg_source_id" if _has_ids(path) else "NULL"
        rows.extend(_read(path, f"""
            SELECT hazard, provider, region, year, filename, imported_at, {source_id}, ? FROM {TABLE}
        """, (path.name,)))
    return sorted(rows, key=lambda row: (row[5], row[0], row[4]), reverse=True)


def write_history_csv(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_COLUMNS)
        writer.writerows(rows)


def imported_shapefiles(path):
    return {name.rsplit(" / ", 1)[-1].casefold() for name, in
            _read(path, f"SELECT filename FROM {TABLE} WHERE lower(filename) LIKE '%.shp'")}
