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
            "properties": {"A40_003": "0.5m未満"} if properties is None else properties,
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
