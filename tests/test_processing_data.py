from pathlib import Path
from unittest.mock import patch

from qgis.core import QgsFeature, QgsGeometry, QgsRectangle, QgsVectorLayer

from converter import flood_area
from converter.processing_data import ProcessingData, publish, status


def _slope(master, angle):
    layer = QgsVectorLayer("Polygon?crs=EPSG:3857&field=G04d_010:double", "slope", "memory")
    for x, value in ((19990, 5), (20200, angle)):
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, 10, x + 20, 50)))
        f.setAttributes([value])
        assert layer.dataProvider().addFeatures([f])[0]
    layer.updateExtents()
    flood_area.save_cache(master / "g04_slope.gpkg", layer)


def _snapshot(root):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes())
            for p in root.rglob("*") if p.is_file()}


def test_manual_publish_and_independent_relocation(qgis_app, tmp_path):
    master, data = tmp_path / "master", tmp_path / "data"
    master.mkdir()
    data.mkdir()
    _slope(master, 7)
    assert status(master, data) == {"g04": "未作成"}
    assert not list(data.iterdir())
    assert publish(master, data, ["g04"]) == {"傾斜度": 2}
    before = _snapshot(data)
    master = master.rename(tmp_path / "different drive")
    data = data.rename(tmp_path / "portable")
    assert status(master, data) == {"g04": "作成済み"}
    assert publish(master, data, ["g04"]) == {"傾斜度": 0}
    master.rename(tmp_path / "offline")
    area = QgsRectangle(19950, 0, 20250, 100)
    polygons = ProcessingData(data).polygons("g04", area)
    assert sorted((f["G04d_010"], f.geometry().area()) for f in polygons.getFeatures()) == [(5, 800), (7, 800)]
    assert _snapshot(data) == before
    missing = next((data / "g04").glob("*.gpkg"))
    missing.rename(tmp_path / "missing.gpkg")
    try:
        ProcessingData(data).polygons("g04", area)
    except ValueError as exc:
        assert missing.name in str(exc)
    else:
        raise AssertionError("Missing file treated as an empty tile")
    assert not missing.exists()


def test_explicit_update_only_replaces_changed_tiles(qgis_app, tmp_path):
    master, data = tmp_path / "master", tmp_path / "data"
    master.mkdir()
    data.mkdir()
    _slope(master, 7)
    publish(master, data, ["g04"])
    before = _snapshot(data)
    _slope(master, 9)
    assert _snapshot(data) == before

    def cancel(done_label, done, total):
        if total and done == total:
            raise InterruptedError()

    try:
        publish(master, data, ["g04"], cancel)
    except InterruptedError:
        pass
    else:
        raise AssertionError("Cancellation ignored")
    assert _snapshot(data) == before

    original = Path.replace

    def fail_index(path, target):
        if target == data / "index.json":
            raise OSError("index unavailable")
        return original(path, target)

    with patch.object(Path, "replace", fail_index):
        try:
            publish(master, data, ["g04"])
        except OSError:
            pass
        else:
            raise AssertionError("Expected commit failure")
    assert _snapshot(data) == before
    assert publish(master, data, ["g04"]) == {"傾斜度": 1}
    unchanged = Path("g04/g04_0_0_c.gpkg")
    assert _snapshot(data)[unchanged] == before[unchanged]
    result = ProcessingData(data).polygons("g04", QgsRectangle(19950, 0, 20250, 100))
    assert sorted(f["G04d_010"] for f in result.getFeatures()) == [5, 9]
