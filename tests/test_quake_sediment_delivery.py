from pathlib import Path
from zipfile import ZipFile

from converter.seamless_import import _excluded_sediment_line, _metadata
from converter.sediment_tiles import HAZARD, import_sediment_files


def test_jshis_map_reference_year(tmp_path):
    name = "P-Y2024-MAP-MAX-TTL_MTTL-SHAPE"
    expected = ("J-SHIS", "全国", 2024)
    assert _metadata(Path(name + ".shp"), "") == expected
    assert _metadata(Path("input.shp"), name + ".zip") == expected
    assert _metadata(Path("P-Y2024-not-a-map.shp"), "") == ("", "", None)


def test_a33_excludes_only_line_delivery(tmp_path):
    assert _excluded_sediment_line(HAZARD, Path(r"A33-25_34_GEOJSON\A33-25_34Line.geojson"))
    assert _excluded_sediment_line(HAZARD, Path("A33-25_34Line.shp"))
    assert not _excluded_sediment_line(HAZARD, Path("A33-25_34Polygon.geojson"))
    assert not _excluded_sediment_line(HAZARD, Path("otherLine.geojson"))
    assert not _excluded_sediment_line("地震", Path("A33-25_34Line.geojson"))


def test_a33_mixed_zip_imports_only_polygons(tmp_path):
    archive = tmp_path / "A33-25_00_GEOJSON.zip"
    with ZipFile(archive, "w") as z:
        z.writestr(r"A33-25_34_GEOJSON\A33-25_34Line.geojson", b"never open this file")
        z.writestr("A33-25_34Polygon.geojson", (
            '{"type":"FeatureCollection","features":[{"type":"Feature","properties":{"A33_003":"34"},'
            '"geometry":{"type":"Polygon","coordinates":[[[132,34],[133,34],[133,35],[132,34]]]}}]}'
        ))
    result = import_sediment_files(tmp_path, tmp_path / "a33_sediments.gpkg")
    assert result.imported == 1 and not result.errors and archive.exists()


def test_a33_line_only_keeps_original(tmp_path):
    src = tmp_path / "input"
    src.mkdir()
    archive = src / "A33-25_34.zip"
    with ZipFile(archive, "w") as z:
        z.writestr("A33-25_34Line.geojson", b"")
    master = tmp_path / "a33_sediments.gpkg"
    result = import_sediment_files(src, master)
    assert result.errors and not result.imported and archive.exists() and not master.exists()
