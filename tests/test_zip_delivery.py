import json
from unittest.mock import patch
from zipfile import ZipFile

from osgeo import gdal

from converter.flood_import import import_flood_files
from converter.import_history import import_history


def _feature(code, depth=1):
    return json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature", "id": 0,
        "properties": {"FID": 0, "A31_101": code, "A31_105": depth},
        "geometry": {"type": "Polygon", "coordinates": [
            [[141, 42], [141.01, 42], [141.01, 42.01], [141, 42]]
        ]},
    }]})


def test_previously_imported_shp_not_duplicated(tmp_path):
    src = tmp_path / "source"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    geo = tmp_path / "A31-10-21_0100010001.geojson"
    geo.write_text(_feature("0100010001"))
    with gdal.VectorTranslate(str(geo.with_suffix(".shp")), str(geo), format="ESRI Shapefile"):
        pass
    for dual in (False, True):
        with ZipFile(src / "A31-21_01_GML.zip", "w") as z:
            for path in tmp_path.glob("A31-*.*"):
                if path.suffix != ".geojson":
                    z.write(path, "SHP/" + path.name)
            if dual:
                z.write(geo, "GEOJSON/" + geo.name)
        result = import_flood_files(src, master)
        assert not result.errors, result
        assert (result.imported, result.skipped) == ((0, 1) if dual else (1, 0))
    assert len(import_history(tmp_path)) == 1


def test_zip_format_pairs_keep_separate_scenarios(tmp_path):
    from converter import seamless_import as si
    src = tmp_path / "input"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    stem = "A31-10-21_0100010001"
    with ZipFile(src / "A31-21_01_GML.zip", "w") as z:
        for depth, (shp, geo) in enumerate([
            ("SHP", "GEOJSON"), ("Shapefile", "GeoJSON形式"), ("シェープファイル形式", "geojson"),
        ], 1):
            z.writestr(f"{depth}/{shp}/{stem}.SHP", b"not needed")
            z.writestr(f"{depth}/{geo}/{stem}.geojson", _feature("0100010001", depth))
    with patch.object(si, "extract_member", wraps=si.extract_member) as extract:
        result = import_flood_files(src, master)
        assert (result.errors, result.imported) == ([], 3)
        assert [call.args[1].path.suffix for call in extract.call_args_list] == [".geojson"] * 3
        assert import_flood_files(src, master).skipped == 3
        assert extract.call_count == 3
    rows = import_history(tmp_path)
    assert len(rows) == 3 and all(row[4].endswith(".geojson") for row in rows)
    assert {row[6] for row in rows} == {1, 2, 3}


def test_shp_then_dual_format_zip_in_one_import(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    geo = tmp_path / "A31-10-21_0100010001.geojson"
    geo.write_text(_feature("0100010001"))
    with gdal.VectorTranslate(str(geo.with_suffix(".shp")), str(geo), format="ESRI Shapefile"):
        pass
    for number in (1, 2):
        with ZipFile(src / f"A31-21_01_{number}.zip", "w") as z:
            for part in tmp_path.glob("A31-*.*"):
                if part != geo:
                    z.write(part, "SHP/" + part.name)
            if number == 2:
                z.write(geo, "GEOJSON/" + geo.name)
    result = import_flood_files(src, master)
    assert (result.imported, result.skipped, result.errors) == (1, 1, [])
    assert import_flood_files(src, master).skipped == 2
    assert len(import_history(tmp_path)) == 1


def test_zip_geojson_preference_keeps_delivery_region(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    stem = "A31-10-21_8101030024"
    with ZipFile(src / "A31-21_01_GML.zip", "w") as z:
        z.writestr(f"SHP/{stem}.shp", b"unused")
        z.writestr(f"GEOJSON/{stem}.geojson", _feature("8101030024"))
    result = import_flood_files(src, tmp_path / "a31_flood.gpkg")
    assert result.imported == 1 and not result.errors
    row, = import_history(tmp_path)
    assert row[2:5] == ("北海道（01）", 2021, f"A31-21_01_GML.zip / {stem}.geojson")
