"""Record published data imports in the same transaction as the master features."""

import csv
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

from osgeo import gdal


TABLE = "gpkgext_hmg_import_history"
CSV_COLUMNS = ("データ種別", "配布元", "対象地域", "公表年度", "元ファイル名", "取り込み日時")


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


def record_import(dataset, hazard, item):
    execute_sql(dataset, f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            sha256 TEXT PRIMARY KEY, hazard TEXT NOT NULL, provider TEXT,
            region TEXT, year INTEGER, filename TEXT NOT NULL, imported_at TEXT NOT NULL
        )
    """)
    values = (
        item.digest, hazard, item.provider, item.region, item.year, item.filename,
        datetime.now(timezone.utc).isoformat(timespec="seconds"),
    )
    execute_sql(dataset, f"INSERT INTO {TABLE} VALUES ({', '.join(map(_quote, values))})")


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
        rows.extend(_read(path, f"""
            SELECT hazard, provider, region, year, filename, imported_at FROM {TABLE}
        """))
    return sorted(rows, key=lambda row: (row[-1], row[0], row[4]), reverse=True)


def write_history_csv(path, rows):
    with Path(path).open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(CSV_COLUMNS)
        writer.writerows(rows)
