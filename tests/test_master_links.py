"""Cross-check each feature against its source, including unknown and legacy years."""
import csv
import json
import sqlite3
from contextlib import closing
from unittest.mock import patch

from osgeo import gdal

from converter.flood_import import import_flood_files
from converter.import_history import TABLE, import_history, write_history_csv
from converter.landuse import import_landuse_2021
from converter.sediment_tiles import import_sediment_files
from converter.seamless_import import import_vectors
from converter.tsunami_import import import_surge_files, import_tsunami_files
from converter.vector_import import translate_to_gpkg


def _sample(path, attrs, tag):
    features = []
    for i in range(2):
        x = 139 + i * .01
        features.append({
            "type": "Feature", "properties": dict(attrs, tag=tag),
            "geometry": {"type": "Polygon", "coordinates": [
                [[x, 35], [x + .001, 35], [x + .001, 35.001], [x, 35]]
            ]},
        })
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}), encoding="utf-8")


def test_master_links_all_layers(tmp_path):
    for key, name, stem, year, props, load in (
        ("a31_flood", "洪水", "A31-21_01", 2021, {"A31_105": 1}, import_flood_files),
        ("a40_tsunami", "津波", "A40-20_14", 2020, {"A40_003": "0.3m未満"}, import_tsunami_files),
        ("a49_storm_surge", "高潮", "A49-20_13", 2020,
         {"A49_002": "13", "A49_003": "0.5m未満"}, import_surge_files),
        ("a33_sediments", "土砂災害警戒区域", "A33-25_34Polygon", 2025, {"A33_003": "34"}, import_sediment_files),
        ("a46_landslip", "地すべり", "A46-a-15_12", 2015, {"A46-a_001": 1}, None),
        ("a48_disaster", "災害危険区域", "A48-21_13", 2021, {"A48_001": 1}, None),
        ("g04_slope", "傾斜度", "G04-d-11_5239-jgd", 2011, {"G04d_010": 2}, None),
        ("b01_earthquake", "地震", "P-Y2024-MAP-MAX-TTL_MTTL-SHAPE", 2024, {"T30_I60_PS": .1}, None),
        ("l03_landuse_2021", "土地利用", "L03-b-21_5239", 2021, {"L03b_002": "0500"}, import_landuse_2021),
    ):
        src = tmp_path / key
        src.mkdir()
        master = tmp_path / (key + ".gpkg")
        land = load is import_landuse_2021

        def run():
            if load is None:
                return import_vectors(src, master, name)
            return load(src, tmp_path if land else master)

        expected = []
        for tag, base in enumerate([stem, "L03-b-21_5339" if land else "unknown"], 1):
            path = src / (base + ".geojson")
            if land or key == "b01_earthquake":
                attrs = dict(props, L03b_001=base[-4:] + "000000") if land else props
                _sample(path, attrs, tag)
                with gdal.VectorTranslate(str(path.with_suffix(".shp")), str(path), format="ESRI Shapefile"):
                    pass
                path.unlink()
                path = path.with_suffix(".shp")
            else:
                _sample(path, dict(props, hmg_source_id=999, hmg_year=1901), tag)
            result = run()
            assert (result.imported, result.skipped, result.errors) == (1, tag - 1, []), (key, result)
            expected.append((tag, year if tag == 1 or land else None, tag, path.name, 2))
        assert run().skipped == 2
        with closing(sqlite3.connect(master)) as db:
            rows = db.execute(f"""
                SELECT m.tag, m.hmg_year, m.hmg_source_id, h.filename, count(*)
                FROM {key} m LEFT JOIN {TABLE} h
                  ON m.hmg_source_id=h.hmg_source_id AND m.hmg_year IS h.year
                GROUP BY 1,2,3,4 ORDER BY 1
            """).fetchall()
            assert rows == expected, (key, rows)
            assert db.execute(f"SELECT count(*) FROM {TABLE}").fetchone() == (2,)
    history = import_history(tmp_path)
    assert len(history) == 18
    write_history_csv(tmp_path / "history.csv", history)
    with (tmp_path / "history.csv").open(encoding="utf-8-sig") as f:
        exported = list(csv.DictReader(f))
    assert len({(r["マスター"], r["履歴ID"]) for r in exported}) == 18


def test_legacy_history_migration_and_rollback(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    master = tmp_path / "a40_tsunami.gpkg"
    old = tmp_path / "old.geojson"
    _sample(old, {"A40_003": "0.3m未満", "hmg_year": 2016}, 1)
    translate_to_gpkg(master, str(old), master.stem, "津波")
    with closing(sqlite3.connect(master)) as db:
        db.execute(f"""CREATE TABLE {TABLE}(sha256 TEXT PRIMARY KEY, hazard TEXT, provider TEXT,
                   region TEXT, year INTEGER, filename TEXT, imported_at TEXT)""")
        db.execute(f"INSERT INTO {TABLE} VALUES ('legacy','津波','','',2016,'old.geojson','2020-01-01')")
        db.commit()
        old_rows = db.execute("SELECT fid,geom,hmg_year FROM a40_tsunami").fetchall()
    before = import_history(tmp_path)
    assert before[0][6] is None
    _sample(src / "A40-20_14.geojson", {"A40_003": "0.3m未満"}, 2)
    from converter.import_history import record_import

    def fail(*args):
        record_import(*args)
        raise OSError("simulated failure after history insertion")

    with patch("converter.seamless_import.record_import", fail):
        result = import_tsunami_files(src, master)
    assert result.errors and not result.imported
    assert import_history(tmp_path) == before
    with closing(sqlite3.connect(master)) as db:
        for table in (TABLE, master.stem):
            assert "hmg_source_id" not in [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
    result = import_tsunami_files(src, master)
    assert result.imported == 1, result
    with closing(sqlite3.connect(master)) as db:
        assert db.execute("SELECT fid,geom,hmg_year FROM a40_tsunami WHERE hmg_source_id IS NULL").fetchall() == old_rows
        assert db.execute(f"SELECT filename,hmg_source_id FROM {TABLE} ORDER BY year").fetchall() == [
            ("old.geojson", None), ("A40-20_14.geojson", 1)]
        assert db.execute("SELECT count(*) FROM a40_tsunami WHERE hmg_source_id=1 AND hmg_year=2020").fetchone() == (2,)
