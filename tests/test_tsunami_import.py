import json
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from osgeo import gdal, ogr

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
            archive.writestr(f"A40-{year}_07/A40-{year}_07.geojson", _geojson(1).replace("140.01", f"140.{year}"))
            # The same layer is sometimes distributed in both formats.
            archive.writestr(f"A40-{year}_07/A40-{year}_07.shp", b"unused")
    (source / "undated.geojson").write_text(_geojson(1), encoding="utf-8")
    import_tsunami_files(source, output)
    dataset = ogr.Open(str(output))
    layer = dataset.GetLayer()
    assert sorted((f["hmg_year"] or 0, f["source_fid"]) for f in layer) == [
        (0, 1), (2021, 1), (2023, 1),
    ]

def test_tsunami_import_closes_extracted_input_before_cleanup(tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    with ZipFile(source / "A40-20_14_GML.zip", "w") as archive:
        archive.writestr("A40-20_14.geojson", _geojson(1))

    closed_inputs = []
    exit_dataset = gdal.Dataset.__exit__

    def record_close(dataset, *error):
        path = Path(dataset.GetDescription())
        if path.suffix == ".geojson":
            assert path.is_file()
            closed_inputs.append(path)
        return exit_dataset(dataset, *error)

    with patch.object(gdal.Dataset, "__exit__", record_close):
        import_tsunami_files(source, tmp_path / "a40_tsunami.gpkg")

    assert closed_inputs
    assert len(set(closed_inputs)) == 1
    assert not closed_inputs[0].exists()
