import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from osgeo import gdal

from converter.flood_import import import_flood_files
from converter.import_history import import_history
from converter.seamless_import import _metadata, plan_inputs
from converter.zip_delivery import archive_folder, archive_zip, file_hash


def _feature(code, depth=1):
    return json.dumps({"type": "FeatureCollection", "features": [{
        "type": "Feature", "id": 0,
        "properties": {"FID": 0, "A31_101": code, "A31_105": depth},
        "geometry": {"type": "Polygon", "coordinates": [
            [[141, 42], [141.01, 42], [141.01, 42.01], [141, 42]]
        ]},
    }]})


def _write_zip(path, code, depth=1):
    with ZipFile(path, "w") as z:
        z.writestr(f"01/GEOJSON/A31-10-21_{code}.geojson", _feature(code, depth))
        z.writestr(f"01/SHP/A31-10-21_{code}.shp", b"must not read")
        z.writestr(f"01/GML/A31-10-21_{code}.xml", b"unused")


def test_old_and_new_years(tmp_path):
    for file, archive, year, region in (
        ("A31-10-21_0100010001.shp", "A31-21_01_GML.zip", 2021, "北海道（01）"),
        ("A31-20-21_4201600001.geojson", "", 2021, "長崎県（42）"),
        ("A31-10-20_8606040371_01.shp", "", 2020, "管理主体コード 86"),
        ("A31-10-19_86-604-藻川.shp", "", 2019, "管理主体コード 86"),
        ("A31a-20-25_19_8303080323_20.geojson", "", 2025, "山梨県（19）"),
        ("A31-12_01.shp", "", 2012, "北海道（01）"),
    ):
        assert _metadata(Path(file), archive)[1:] == (region, year)


def test_zip_stream_and_history(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    for i in (1, 2):
        _write_zip(src / f"A31-21_01_{i}.zip", f"01000{i}0001")
    reviews = []

    def review(hazard, items):
        assert not list(tmp_path.glob("z-*"))
        reviews.append(len(items))
        return True

    progress = []

    def observe(zip_done, total, done, count, result, current):
        assert len(list(tmp_path.glob("z-*"))) <= 1
        progress.append((zip_done, total, done, count))

    result = import_flood_files(src, master, review=review, progress=observe)
    assert result.imported == 2 and not result.errors, result
    assert reviews == [2] and progress[-1] == (2, 2, 2, 2)
    assert not list(tmp_path.glob("z-*"))
    with gdal.OpenEx(str(master), gdal.OF_VECTOR) as dataset:
        assert sorted((row["source_fid"], row["A31_101"]) for row in dataset.GetLayer()) == [
            (0, "0100010001"), (0, "0100020001")]
    assert len(import_history(tmp_path)) == 2
    with patch("converter.seamless_import.extract_member", side_effect=AssertionError("unexpected")):
        result = import_flood_files(src, master, archive_dir=tmp_path / "archive")
    assert (result.skipped, result.archived, result.errors) == (2, 2, [])
    assert len(list((tmp_path / "archive/2021").glob("*.zip"))) == 2


def test_move_guards(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    dest = tmp_path / "archive"
    master = tmp_path / "a31_flood.gpkg"
    for folder in (src, src / "sub", tmp_path):
        try:
            archive_folder(src, folder)
        except ValueError:
            continue
        raise AssertionError("archive overlap")
    bad = src / "A31-21_01_bad.zip"
    _write_zip(bad, "0100010001", 99)
    with ZipFile(bad, "a") as z:
        z.writestr("second.geojson", _feature("0100020001"))
    valid = src / "A31-21_01_ok.zip"
    _write_zip(valid, "0100030001")
    result = import_flood_files(src, master, archive_dir=dest)
    assert result.errors and result.archived == 1 and bad.exists() and not valid.exists(), result
    valid.write_bytes((dest / "2021" / valid.name).read_bytes())
    with patch("converter.seamless_import._commit", side_effect=AssertionError("unexpected")):
        result = import_flood_files(src, master, archive_dir=dest)
    assert valid.exists() and bad.exists() and result.archived == 0
    assert any("同名" in e for e in result.errors)
    with patch.object(Path, "unlink", side_effect=PermissionError("locked")):
        try:
            archive_zip(valid, tmp_path / "other", 2021, file_hash(valid))
        except PermissionError:
            pass
    assert valid.is_file() and valid.read_bytes() == (tmp_path / "other/2021" / valid.name).read_bytes()


def test_zip_cancel_unknown_conflict(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    archive = tmp_path / "archive"
    zip_path = src / "A31a-23_83_10_SHP.zip"
    with ZipFile(zip_path, "w") as z:
        z.writestr("A31a-10-24_83_8303030001_10.geojson", _feature("0100010001"))
    assert plan_inputs(src, "洪水")[0].items[0].warning
    assert import_flood_files(src, master, review=lambda *_: False, archive_dir=archive).cancelled
    assert not master.exists() and zip_path.exists()
    result = import_flood_files(src, master, archive_dir=archive)
    assert result.errors and zip_path.exists() and not archive.exists()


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


def test_unsafe_and_undated_zip_stays_in_input(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    for name in ("../unsafe", "undated"):
        with ZipFile(src / (Path(name).stem + ".zip"), "w") as z:
            z.writestr(name + ".geojson", _feature("0100010001"))
    result = import_flood_files(src, master, archive_dir=tmp_path / "archive")
    assert result.imported == 1 and len(result.errors) == 2, result
    assert len(list(src.glob("*.zip"))) == 2
    assert not (tmp_path / "unsafe.geojson").exists()


def test_duration_is_not_a_depth_delivery(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    path = src / "A31-21_01_GML.zip"
    _write_zip(path, "0100010001")
    with ZipFile(path, "a") as z:
        z.writestr("03_浸水継続時間/GEOJSON/A31-30-21_0100010001.geojson", b"not depth")
    assert len(plan_inputs(src, "洪水")[0].items) == 1
    result = import_flood_files(src, tmp_path / "a31_flood.gpkg", archive_dir=tmp_path / "archive")
    assert (result.imported, result.archived, result.errors) == (1, 1, [])
    with ZipFile(tmp_path / "archive/2021" / path.name) as z:
        assert any("A31-30-" in name for name in z.namelist())


def test_unknown_file_prevents_archive(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    path = src / "A31-21_01_GML.zip"
    _write_zip(path, "0100010001")
    with ZipFile(path, "a") as z:
        z.writestr("other.geojson", _feature("0100010002").replace("A31_", "unknown_"))
    result = import_flood_files(src, tmp_path / "a31_flood.gpkg", archive_dir=tmp_path / "archive")
    assert result.imported == 1 and result.errors and path.exists() and not result.archived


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
