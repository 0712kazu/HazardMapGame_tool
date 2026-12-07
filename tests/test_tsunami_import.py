import json
from zipfile import ZipFile

from osgeo import ogr

from converter.tsunami_import import import_tsunami_files


def _geojson(fid):
    return json.dumps({
        "type": "FeatureCollection",
        "features": [{
            "type": "Feature",
            "properties": {"FID": fid, "A40_003": "0.5m以上 ～ 1.0m未満"},
            "geometry": {"type": "Polygon", "coordinates": [
                [[140, 37], [140.01, 37], [140.01, 37.01], [140, 37]]
            ]},
        }],
    })


def test_tsunami_import_preserves_years_undated_files_and_repeated_source_ids(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    output = tmp_path / "a40_tsunami.gpkg"
    for year in (21, 23):
        with ZipFile(source / f"A40-{year}_07_GML.zip", "w") as archive:
            archive.writestr(f"A40-{year}_07/A40-{year}_07.geojson", _geojson(1))
            # The same layer is sometimes distributed in both formats.
            archive.writestr(f"A40-{year}_07/A40-{year}_07.shp", b"unused")
    (source / "undated.geojson").write_text(_geojson(1), encoding="utf-8")
    import_tsunami_files(source, output)
    dataset = ogr.Open(str(output))
    layer = dataset.GetLayer()
    assert sorted((f["hmg_year"] or 0, f["source_fid"]) for f in layer) == [
        (0, 1), (2021, 1), (2023, 1),
    ]
