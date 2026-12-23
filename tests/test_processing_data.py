from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from zipfile import ZipFile

from qgis.core import QgsFeature, QgsGeometry, QgsRectangle, QgsVectorLayer

from converter import flood_area, processing_data
from converter.processing_data import ProcessingData, export_zip, publish, status


def _slope(master, angle):
    layer = QgsVectorLayer("Polygon?crs=EPSG:3857&field=G04d_010:double", "slope", "memory")
    for x, value in ((19990, 5), (20200, angle)):
        f = QgsFeature(layer.fields())
        f.setGeometry(QgsGeometry.fromRect(QgsRectangle(x, 10, x + 20, 50)))
        f.setAttributes([value])
        assert layer.dataProvider().addFeatures([f])[0]
    layer.updateExtents()
    flood_area.save_cache(master / "g04_slope.gpkg", layer)


def _snapshot(root, *, published_only=False):
    return {p.relative_to(root): (p.stat().st_mtime_ns, p.read_bytes())
            for p in root.rglob("*") if p.is_file()
            and not (published_only and p.relative_to(root).parts[0] == "work-g04")}


def test_export_zip_round_trip(qgis_app, tmp_path):
    master, data, restored = (tmp_path / name for name in ("master", "data", "restored"))
    for folder in (master, data, restored):
        folder.mkdir()
    _slope(master, 7)
    publish(master, data, ["g04"])
    (data / "work-g04").mkdir()
    (data / "work-g04" / "staged.gpkg").write_bytes(b"incomplete")
    (data / "master.gpkg").write_bytes(b"not published")
    (data / "logs").mkdir()
    (data / "logs" / "report.txt").write_bytes(b"not published")
    (data / "custom.gpkg").write_bytes((data / "g04/g04_0_0_c.gpkg").read_bytes())
    before = _snapshot(data)
    destination = tmp_path / "data.zip"
    export_zip(data, destination, custom_name="custom")
    with ZipFile(destination) as archive:
        assert set(archive.namelist()) == {
            "index.json", "g04/g04_0_0_c.gpkg", "g04/g04_1_0_c.gpkg", "custom.gpkg",
        }
        archive.extractall(restored)
    area = QgsRectangle(19950, 0, 20250, 100)
    polygons = ProcessingData(restored).polygons("g04", area)
    assert sorted(f["G04d_010"] for f in polygons.getFeatures()) == [5, 7]
    assert (restored / "custom.gpkg").read_bytes() == before[Path("custom.gpkg")][1]
    assert _snapshot(data) == before


def test_export_zip_preserves_previous_archive_on_cancel_or_missing_tile(qgis_app, tmp_path):
    master, data = tmp_path / "master", tmp_path / "data"
    master.mkdir()
    data.mkdir()
    _slope(master, 7)
    publish(master, data, ["g04"])
    destination = tmp_path / "data.zip"
    export_zip(data, destination)
    original = destination.read_bytes()

    def cancel(done, _total, _name):
        if done:
            raise InterruptedError()

    with TestCase().assertRaises(InterruptedError):
        export_zip(data, destination, progress=cancel)
    (data / "g04/g04_0_0_c.gpkg").unlink()
    with TestCase().assertRaisesRegex(ValueError, "g04_0_0_c[.]gpkg"):
        export_zip(data, destination)
    assert destination.read_bytes() == original
    assert not list(tmp_path.glob(".hmg-zip-*"))
    assert not (data / ".hmg.lock").exists()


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
    assert _snapshot(data, published_only=True) == before
    assert status(master, data)["g04"] == "再開可能"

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
    assert _snapshot(data, published_only=True) == before
    with patch.object(processing_data, "_build", side_effect=AssertionError("unnecessary rebuild")):
        assert publish(master, data, ["g04"]) == {"傾斜度": 1}
    assert not (data / "work-g04").exists()
    unchanged = Path("g04/g04_0_0_c.gpkg")
    assert _snapshot(data)[unchanged] == before[unchanged]
    result = ProcessingData(data).polygons("g04", QgsRectangle(19950, 0, 20250, 100))
    assert sorted(f["G04d_010"] for f in result.getFeatures()) == [5, 9]


def test_tile_log_distinguishes_staged_and_published(qgis_app, tmp_path):
    from converter.job_progress import observe

    master, data = tmp_path / "master", tmp_path / "data"
    master.mkdir()
    data.mkdir()
    _slope(master, 7)
    events = []

    def stop_after_one(label, done, total):
        if done == 1 and total == 2:
            raise InterruptedError("stop")

    with observe(None, events.append):
        try:
            publish(master, data, ["g04"], stop_after_one)
        except InterruptedError:
            pass
        else:
            raise AssertionError("更新が中止されませんでした")
        assert any("作業フォルダー" in event and "work-" in event for event in events)
        assert any("0_0 一時保存完了" in event for event in events)
        assert not any("確定完了" in event for event in events)
        assert not (data / "index.json").exists()
        events.clear()
        assert publish(master, data, ["g04"]) == {"傾斜度": 2}
        assert "確定完了" in events[-1]
        events.clear()
        assert publish(master, data, ["g04"]) == {"傾斜度": 0}
        assert sum("確定済みを再利用" in event for event in events) == 2


def test_resume_checks_source_and_staged_bytes(qgis_app, tmp_path):
    for case in ("unchanged", "corrupt", "source"):
        master, data = tmp_path / (case + "-master"), tmp_path / case
        master.mkdir()
        data.mkdir()
        _slope(master, 7)

        def stop(label, done, total):
            if total and done == total:
                raise InterruptedError()

        try:
            publish(master, data, ["g04"], stop)
        except InterruptedError:
            pass
        assert status(master, data)["g04"] == "再開可能"
        if case == "corrupt":
            # Same length, different content.
            with (data / "work-g04/g04/g04_1_0_c.gpkg").open("r+b") as f:
                f.write(b"bad")
        elif case == "source":
            _slope(master, 9)
        with patch.object(processing_data, "_build", wraps=processing_data._build) as build:
            assert publish(master, data, ["g04"]) == {"傾斜度": 2}
            assert build.call_count == (0 if case == "unchanged" else 1)
        result = ProcessingData(data).polygons("g04", QgsRectangle(19950, 0, 20250, 100))
        assert sorted(f["G04d_010"] for f in result.getFeatures()) == [5, 9 if case == "source" else 7]


def test_crash_during_commit_before_and_after_index(qgis_app, tmp_path):
    # Bypass normal Exception rollback, leaving the same files as a process exit.
    class Crash(BaseException):
        pass

    for point in ("first", "backup", "replace", "index"):
        master, data = tmp_path / (point + "-master"), tmp_path / point
        master.mkdir()
        data.mkdir()
        if point != "first":
            _slope(master, 7)
            publish(master, data, ["g04"])
        _slope(master, 9)
        replace = Path.replace

        def interrupt(path, target):
            result = replace(path, target)
            if ((point == "first" and target == data / "g04/g04_0_0_c.gpkg")
                    or (point == "backup" and target.suffix == ".old")
                    or (point == "replace" and target == data / "g04/g04_1_0_c.gpkg")
                    or (point == "index" and target == data / "index.json")):
                raise Crash()
            return result

        with patch.object(Path, "replace", interrupt):
            try:
                publish(master, data, ["g04"])
            except Crash:
                pass
        assert status(master, data)["g04"] == "復旧して再開"
        try:
            ProcessingData(data)
        except ValueError as exc:
            assert "未完了" in str(exc)
        else:
            raise AssertionError("Partial publication visible")
        with patch.object(processing_data, "_build", side_effect=AssertionError("unnecessary rebuild")):
            publish(master, data, ["g04"])
        assert status(master, data)["g04"] == "作成済み"
        assert not (data / "work-g04").exists()
        result = ProcessingData(data).polygons("g04", QgsRectangle(19950, 0, 20250, 100))
        assert sorted(f["G04d_010"] for f in result.getFeatures()) == [5, 9]


def test_portable_copy_after_resume(qgis_app, tmp_path):
    from shutil import copyfile, copytree

    master, data, portable = (tmp_path / name for name in ("master", "data", "portable"))
    master.mkdir()
    data.mkdir()
    _slope(master, 7)

    def stop(label, done, total):
        if total and done == 1:
            raise InterruptedError()

    try:
        publish(master, data, ["g04"], stop)
    except InterruptedError:
        pass
    with patch.object(processing_data, "_build", wraps=processing_data._build) as build:
        publish(master, data, ["g04"])
        assert build.call_count == 1
    portable.mkdir()
    copyfile(data / "index.json", portable / "index.json")
    copytree(data / "g04", portable / "g04")
    master.rename(tmp_path / "disconnected")
    data.rename(tmp_path / "original")
    layer = ProcessingData(portable).polygons("g04", QgsRectangle(19950, 0, 20250, 100))
    assert sorted(f["G04d_010"] for f in layer.getFeatures()) == [5, 7]
