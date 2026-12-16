import csv
import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from osgeo import gdal

from converter.flood_import import import_flood_files
from converter.import_history import import_history, record_import, write_history_csv
from converter.tsunami_import import import_tsunami_files
from converter.vector_import import translate_to_gpkg


def _polygon(x, properties=None):
    return json.dumps({
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {"A40_003": "0.3m未満"} if properties is None else properties,
            "geometry": {"type": "Polygon", "coordinates": [
                [[x, 35], [x + 0.01, 35], [x + 0.01, 35.01], [x, 35]]
            ]},
        }],
    })


def _count(path):
    with gdal.OpenEx(str(path), gdal.OF_VECTOR) as dataset:
        assert dataset.GetLayerCount() == 1
        return dataset.GetLayerByName(path.stem).GetFeatureCount()


def test_flood_river_delivery_metadata(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    master = tmp_path / "a31_flood.gpkg"

    with ZipFile(source / "A31a-25_19_20_GEOJSON.zip", "w") as archive:
        archive.writestr(
            r"20_maximum\A31a-20-25_19_8303080323_20.geojson", _polygon(138, {"A31a_205": 1}),
        )
    (source / "A31a-10-25_19_8303080323_20.geojson").write_text(_polygon(139, {"A31a_105": 1}))
    (source / "A31-20_14.geojson").write_text(_polygon(140, {"A31_001": 11}))

    result = import_flood_files(source, master)
    assert (result.imported, result.skipped, result.errors) == (3, 0, []), result
    rows = import_history(tmp_path)
    assert sorted(row[1:4] for row in rows) == [
        ("国土数値情報", "山梨県（19）", 2025),
        ("国土数値情報", "山梨県（19）", 2025),
        ("国土数値情報", "神奈川県（14）", 2020),
    ]


def test_history_keeps_legacy_and_skips_renamed_content(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    master = tmp_path / "a40_tsunami.gpkg"
    legacy = tmp_path / "legacy.geojson"
    legacy.write_text(_polygon(138), encoding="utf-8")
    translate_to_gpkg(master, str(legacy), master.stem, "津波")
    assert import_history(tmp_path) == []

    with ZipFile(source / "A40-20_14_GML.zip", "w") as archive:
        archive.writestr("A40-20_14.geojson", _polygon(139))
    # Same data repackaged/unpacked under a different filename.
    (source / "renamed.geojson").write_text(_polygon(139), encoding="utf-8")
    undated = source / "undated.geojson"
    undated.write_text(_polygon(140), encoding="utf-8")
    (source / "bad.geojson").write_text("not GeoJSON", encoding="utf-8")

    result = import_tsunami_files(source, master)
    assert (result.imported, result.skipped, len(result.errors)) == (2, 1, 1)
    assert _count(master) == 3
    rows = import_history(tmp_path)
    assert {row[3] for row in rows} == {2020, None}
    assert any(row[1:4] == ("国土数値情報", "都道府県コード 14", 2020) for row in rows)
    undated.write_text(_polygon(141), encoding="utf-8")
    result = import_tsunami_files(source, master)
    assert (result.imported, result.skipped, len(result.errors)) == (1, 2, 1)
    assert _count(master) == 4
    assert len(import_history(tmp_path)) == 3

    path = tmp_path / "history.csv"
    write_history_csv(path, import_history(tmp_path))
    assert path.read_bytes().startswith(b"\xef\xbb\xbf")
    with path.open(encoding="utf-8-sig", newline="") as handle:
        records = list(csv.DictReader(handle))
    assert {row["公表年度"] for row in records} == {"2020", ""}


def test_history_failure_rolls_back_one_delivery_and_can_retry(tmp_path):
    master = tmp_path / "a40_tsunami.gpkg"
    source = tmp_path / "source"
    source.mkdir()
    (source / "first.geojson").write_text(_polygon(137), encoding="utf-8")
    assert import_tsunami_files(source, master).imported == 1
    (source / "failure.geojson").write_text(_polygon(138), encoding="utf-8")
    (source / "success.geojson").write_text(_polygon(139), encoding="utf-8")

    def fail_record(dataset, hazard, item):
        if item.filename == "failure.geojson":
            raise OSError("simulated history write failure")
        record_import(dataset, hazard, item)

    with patch("converter.seamless_import.record_import", fail_record):
        result = import_tsunami_files(source, master)
    assert (result.imported, result.skipped, len(result.errors)) == (1, 1, 1)
    assert _count(master) == 2
    assert {row[4] for row in import_history(tmp_path)} == {"first.geojson", "success.geojson"}
    assert import_tsunami_files(source, master).imported == 1
    assert _count(master) == 3


def test_landuse_updates_only_the_changed_sheet(tmp_path):
    from converter.landuse import import_landuse_2021

    source = tmp_path / "source"
    source.mkdir()
    legacy = tmp_path / "l03_landuse.gpkg"
    legacy.write_bytes(b"previous master")
    master = tmp_path / "l03_landuse_2021.gpkg"

    def write_sheet(sheet, code):
        stem = f"L03-b-21_{sheet}"
        original = tmp_path / f"{stem}.geojson"
        data = json.loads(_polygon(139))
        data["features"][0]["properties"] = {"L03b_001": f"{sheet}000000", "L03b_002": code}
        original.write_text(json.dumps(data), encoding="utf-8")
        with gdal.VectorTranslate(
            str(source / f"{stem}.shp"), str(original), format="ESRI Shapefile",
        ):
            pass

    write_sheet("5239", "0500")
    write_sheet("5339", "0700")
    assert import_landuse_2021(source, tmp_path).imported == 2
    assert import_landuse_2021(source, tmp_path).skipped == 2
    write_sheet("5239", "0200")
    result = import_landuse_2021(source, tmp_path)
    assert (result.imported, result.skipped, result.errors) == (1, 1, [])
    assert legacy.read_bytes() == b"previous master"
    with gdal.OpenEx(str(master), gdal.OF_VECTOR) as dataset:
        assert sorted((f["L03b_001"], f["L03b_002"]) for f in dataset.GetLayer()) == [
            ("5239000000", "0200"), ("5339000000", "0700"),
        ]


def test_flood_code_migration_preserves_old_ranks_and_backups(tmp_path):
    import sqlite3
    from contextlib import closing

    source = tmp_path / "input"
    source.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    (source / "old.geojson").write_text(_polygon(138, {"A31_201": 2}))
    assert import_flood_files(source, master).imported == 1
    (source / "new.geojson").write_text(_polygon(139, {"A31_201": 8303080418, "A31_205": 1}))
    (source / "zero.geojson").write_text(_polygon(140, {"A31_201": "0303080419", "A31_205": 3}))
    result = import_flood_files(source, master)
    assert (result.imported, result.skipped, result.errors) == (2, 1, [])
    backup, = (tmp_path / "backup").glob("*.gpkg")
    with closing(sqlite3.connect(backup)) as db:
        old = db.execute("SELECT fid, geom, A31_201 FROM a31_flood").fetchall()
        assert len(old) == 1 and old[0][2] == 2
    with closing(sqlite3.connect(master)) as db:
        assert db.execute("SELECT fid, geom, CAST(A31_201 AS INTEGER) FROM a31_flood WHERE fid=1").fetchall() == old
        assert db.execute("SELECT A31_201, A31_205 FROM a31_flood ORDER BY fid").fetchall() == [
            ("2", None), ("8303080418", 1), ("0303080419", 3)]
        assert db.execute("SELECT count(*) FROM rtree_a31_flood_geom").fetchone() == (3,)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert len(import_history(tmp_path)) == 3
    assert import_flood_files(source, master).skipped == 3


def test_flood_mismatch_rolls_back_schema_data_history_and_tiles(tmp_path):
    from converter.inundation_updates import inundation_updates
    from converter.vector_import import append_in_transaction

    source = tmp_path / "input"
    source.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    (source / "old.geojson").write_text(_polygon(138, {"A31_101": 3}))
    assert import_flood_files(source, master).imported == 1
    before = import_history(tmp_path), inundation_updates(master)
    (source / "new.geojson").write_text(_polygon(139, {"A31_101": 8303080419, "A31_105": 1}))

    def corrupt(target, *args, **kwargs):
        append_in_transaction(target, *args, **kwargs)
        target.ExecuteSQL("UPDATE a31_flood SET A31_101='2147483647' WHERE fid=2")

    with patch("converter.seamless_import.append_in_transaction", corrupt):
        result = import_flood_files(source, master)
    assert result.imported == 0 and len(result.errors) == 1
    assert "河川コード A31_101" in result.errors[0] and "8303080419" in result.errors[0], result
    assert (import_history(tmp_path), inundation_updates(master)) == before
    with gdal.OpenEx(str(master), gdal.OF_VECTOR) as dataset:
        layer = dataset.GetLayer()
        assert layer.GetLayerDefn().GetFieldIndex("A31_105") == -1
        assert [f["A31_101"] for f in layer] == [3]
    assert import_flood_files(source, master).imported == 1


def test_new_flood_master_stores_numeric_river_codes_as_text(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    (source / "new.geojson").write_text(_polygon(138, {"A31a_201": 8303080418, "A31a_205": 1}))
    result = import_flood_files(source, master)
    assert (result.imported, result.errors) == (1, [])
    with gdal.OpenEx(str(master), gdal.OF_VECTOR) as dataset:
        row = dataset.GetLayer().GetNextFeature()
        assert row["A31a_201"] == "8303080418"
        assert row["A31a_205"] == 1
    assert not (tmp_path / "backup").exists()
