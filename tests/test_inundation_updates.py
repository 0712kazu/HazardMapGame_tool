import json
from unittest.mock import patch

from qgis.core import QgsPointXY, QgsProcessingFeedback, QgsVectorLayer

import constants
from converter import flood_area, seamless2hmg
from converter.flood_import import import_flood_files
from converter.inundation_updates import inundation_updates
from converter.tsunami_import import import_surge_files, import_tsunami_files


def _feature(left, right, properties):
    return {
        "type": "Feature", "properties": properties, "geometry": {
            "type": "Polygon",
            "coordinates": [[[left, 41], [right, 41], [right, 59], [left, 59], [left, 41]]],
        },
    }


def _write(path, features):
    path.write_text(json.dumps({
        "type": "FeatureCollection", "features": features,
        "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
    }), encoding="utf-8")


def _cache_file(directory):
    signature = json.loads((directory / "current.json").read_text())["signature"]
    return flood_area._cache_path(directory, signature)


def _depth_at(directory, x):
    _, depths = flood_area.cached_layers(_cache_file(directory))
    point = QgsPointXY(x, 50)
    return next(f["depth"] for f in depths.getFeatures() if f.geometry().contains(point))


def _check_update(tmp_path, field, import_files, old_props, new_props, original_depth, added_depth):
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    master = tmp_path / f"{field}.gpkg"
    old_file = input_dir / "original.geojson"
    _write(old_file, [
        _feature(61, 99, old_props), _feature(40061, 40079, old_props),
    ])
    assert import_files(input_dir, master).imported == 1
    cache_dir = tmp_path / "cache"
    untouched = cache_dir / "2_0"
    touched = cache_dir / "0_0"
    second_tile = cache_dir / "1_0"
    prepare = seamless2hmg.prepare_imported_inundation_tiles
    with patch.object(seamless2hmg, "_area_cache_directory", side_effect=(
        lambda history, field, variant="": cache_dir / "coastal" if variant else cache_dir
    )):
        assert prepare(master, field, lambda *_: None) == (2, [])
        old_cache = _cache_file(untouched)
        old_cache_time = old_cache.stat().st_mtime_ns
        old_update = (untouched / "import-generation").read_text()
        state_path = untouched / "current.json"
        state = json.loads(state_path.read_text())
        del state["field_count"]  # Layout written by the previous version.
        old_state = json.dumps(state).encode()
        state_path.write_bytes(old_state)

        _write(input_dir / "additional.geojson", [
            _feature(61, 79, new_props), _feature(19991, 20029, new_props),
        ])
        result = import_files(input_dir, master)
        assert (result.imported, result.skipped, result.errors) == (1, 1, [])
        assert [update[:2] for update in inundation_updates(master)] == [(0, 0), (1, 0), (2, 0)]
        assert prepare(master, field, lambda *_: None) == (2, [])
        assert (untouched / "current.json").read_bytes() == old_state
        assert not (cache_dir / "3_0").exists()
        assert _depth_at(touched, 70) == original_depth
        assert _depth_at(touched, 90) == original_depth
        assert _depth_at(touched, 19995) == added_depth
        assert _depth_at(second_tile, 20010) == added_depth

        history = QgsVectorLayer(str(master), field, "ogr")
        assert history.featureCount() == 4
        with patch.object(seamless2hmg, "_build_area_tile", side_effect=AssertionError("expected cache reuse")):
            assert prepare(master, field, lambda *_: None) == (0, [])
            seamless2hmg._prepare_area_tile(
                history, untouched, flood_area.tile_extent(2, 0), flood_area.history_revision(history),
                None, QgsProcessingFeedback(),
            )
        assert _cache_file(untouched) == old_cache
        assert old_cache.stat().st_mtime_ns == old_cache_time
        assert (untouched / "import-generation").read_text() == old_update
        assert _depth_at(untouched, 40070) == original_depth


def test_flood_append_prepares_only_affected_tiles_and_keeps_history(qgis_app, tmp_path):
    _check_update(tmp_path, constants.field_kozui, import_flood_files,
                  {"A31_001": 14}, {"A31a_205": 1}, 3, 0.2)


def test_tsunami_append_prepares_only_affected_tiles_and_keeps_history(qgis_app, tmp_path):
    _check_update(tmp_path, constants.field_tsunami, import_tsunami_files,
                  {"A40_003": "3m以上～5m未満"},
                  {"A40_003": "0.5m以上 ～ 1m未満", "A40_002": "14"}, 4, 0.7)


def test_failed_cache_is_retried_without_reimporting(qgis_app, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    master = tmp_path / "tsunami.gpkg"
    _write(source / "tsunami.geojson", [_feature(61, 79, {"A40_003": "0.5m以上 ～ 1m未満"})])
    assert import_tsunami_files(source, master).imported == 1
    prepare = seamless2hmg.prepare_imported_inundation_tiles
    with patch.object(seamless2hmg, "_area_cache_directory", side_effect=(
        lambda history, field, variant="": tmp_path / ("coastal" if variant else "cache")
    )):
        with patch.object(seamless2hmg, "_build_area_tile", side_effect=OSError("temporary cache error")):
            assert prepare(master, constants.field_tsunami, lambda *_: None) == (
                0, ["区画 0_0: temporary cache error"],
            )
        assert import_tsunami_files(source, master).skipped == 1
        assert prepare(master, constants.field_tsunami, lambda *_: None) == (1, [])
        assert prepare(master, constants.field_tsunami, lambda *_: None) == (0, [])
        assert QgsVectorLayer(str(master), "tsunami", "ogr").featureCount() == 1


def test_gaps_between_parts_are_not_queued(qgis_app, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    master = tmp_path / "flood.gpkg"
    feature = _feature(19961, 19979, {"A31_001": 11})
    other = _feature(40061, 40079, {"A31_001": 11})
    feature["geometry"] = {
        "type": "MultiPolygon",
        "coordinates": [item["geometry"]["coordinates"] for item in (feature, other)],
    }
    _write(source / "flood.geojson", [feature])
    assert import_flood_files(source, master).imported == 1
    assert [update[:2] for update in inundation_updates(master)] == [(0, 0), (2, 0)]


def _surge_feature(x, depth, code="13", northing=4238000):
    feature = _feature(x + 1, x + 19, {"A49_002": code, "A49_003": depth})
    for point in feature["geometry"]["coordinates"][0]:
        point[1] += northing - 40
    return feature


def test_surge_prepares_only_tokyo_tiles_and_reuses_unchanged_cache(qgis_app, tmp_path):
    source = tmp_path / "input"
    source.mkdir()
    master = tmp_path / "a49_storm_surge.gpkg"
    _write(source / "A49-20_13.geojson", [
        _surge_feature(15553000, "3m以上5m未満"), _surge_feature(15561000, "0.5m未満"),
        _surge_feature(15533000, "0.5m未満", "14"),
        _surge_feature(15533000, "0.5m未満", northing=4000000),
    ])
    field = constants.field_tokyo_surge
    prepare = seamless2hmg.prepare_imported_inundation_tiles
    cache_root = tmp_path / "外部 SSD"
    cache_root.mkdir()
    with patch("converter.cache_location.selected_folder", return_value=str(cache_root)):
        assert import_surge_files(source, master).imported == 1
        assert prepare(master, field, lambda *_: None) == (2, [])
        history = seamless2hmg._tokyo_surge_layer(QgsVectorLayer(str(master), field, "ogr"))
        cache = seamless2hmg._area_cache_directory(history, field, seamless2hmg._TOKYO_BAY_CACHE_VARIANT)
        assert cache_root in cache.parents
        untouched = cache / "778_211"
        path = _cache_file(untouched)
        state = path.stat().st_mtime_ns, path.read_bytes()
        del history
        _write(source / "A49-25_13.geojson", [
            _surge_feature(15553000, "0.5m未満"), _surge_feature(15553100, "0.5m未満"),
        ])
        result = import_surge_files(source, master)
        assert (result.imported, result.skipped, result.errors) == (1, 1, [])
        assert prepare(master, field, lambda *_: None) == (1, [])
        layer = QgsVectorLayer(str(master), field, "ogr")
        assert sorted(f["hmg_year"] for f in layer.getFeatures()) == [2020] * 4 + [2025] * 2
        history = seamless2hmg._tokyo_surge_layer(layer)
        with patch.object(seamless2hmg, "_build_area_tile", side_effect=AssertionError("unexpected build")):
            assert prepare(master, field, lambda *_: None) == (0, [])
            for col in (777, 778):
                _, depths = seamless2hmg._prepare_area_tile(
                    history, cache / f"{col}_211", flood_area.tile_extent(col, 211),
                    flood_area.history_revision(history), None, QgsProcessingFeedback(),
                )
                expected = [0.2, 4.0] if col == 777 else [0.2]
                assert sorted(f["depth"] for f in depths.getFeatures()) == expected
        assert _cache_file(untouched) == path
        assert (path.stat().st_mtime_ns, path.read_bytes()) == state


def test_surge_append_to_legacy_master_keeps_unknown_year(qgis_app, tmp_path):
    from qgis.core import NULL
    from contextlib import closing
    import sqlite3
    from converter.import_history import TABLE
    from converter.seamless_import import _payload_digest
    from converter.vector_import import translate_to_gpkg

    source = tmp_path / "input"
    source.mkdir()
    master = tmp_path / "a49_storm_surge.gpkg"
    _write(source / "A49-20_13.geojson", [_surge_feature(15553000, "3m以上5m未満")])
    # Simulate the legacy schema directly. All import_vectors paths now add provenance.
    original = source / "A49-20_13.geojson"
    translate_to_gpkg(master, str(original), master.stem, "高潮")
    with closing(sqlite3.connect(master)) as db:
        db.execute(f"""CREATE TABLE {TABLE}(sha256 TEXT PRIMARY KEY, hazard TEXT, provider TEXT,
                   region TEXT, year INTEGER, filename TEXT, imported_at TEXT)""")
        db.execute(f"INSERT INTO {TABLE} VALUES (?, '高潮', '', '', 2020, ?, '2020-01-01')",
                   (_payload_digest(original), original.name))
        db.commit()
    _write(source / "A49-25_13.geojson", [_surge_feature(15553100, "0.5m未満")])
    _write(source / "undated.geojson", [_surge_feature(15553200, "0.5m未満")])
    result = import_surge_files(source, master)
    assert (result.imported, result.skipped, result.errors) == (2, 1, [])
    layer = QgsVectorLayer(str(master), "surge", "ogr")
    assert [f["hmg_year"] for f in layer.getFeatures()] == [NULL, 2025, NULL]


def test_invalid_delivery_is_rejected_before_writing_and_can_be_corrected(tmp_path):
    from converter.import_history import import_history

    for hazard, load, field, extra, valid, invalid in (
        ("洪水", import_flood_files, "A31_205", {"A31_201": "8303080418"}, 3, 99),
        ("津波", import_tsunami_files, "A40_003", {"A40_002": "14"}, "0.5m以上〜1.0m未満", "不明"),
        ("高潮", import_surge_files, "A49_003", {"A49_002": "13"}, "0.5m未満", "不明"),
    ):
        folder = tmp_path / field
        source = folder / "input"
        source.mkdir(parents=True)
        master = folder / "master.gpkg"
        delivery = source / "addition.geojson"
        good = _feature(61, 79, {**extra, field: valid})
        bad = _feature(81, 99, {**extra, field: invalid})
        _write(delivery, [good, bad, bad])
        result = load(source, master)
        assert result.imported == 0 and not master.exists()
        assert len(result.errors) == 1
        for expected in (hazard, field, str(invalid), "2件", delivery.name):
            assert expected in result.errors[0]

        _write(source / "base.geojson", [_feature(21, 39, {**extra, field: valid})])
        result = load(source, master)
        assert result.imported == 1 and len(result.errors) == 1
        history = import_history(folder)
        generations = inundation_updates(master)
        original = master.read_bytes()
        result = load(source, master)
        assert (result.imported, result.skipped, len(result.errors)) == (0, 1, 1)
        assert master.read_bytes() == original
        assert len(history) == 1 and import_history(folder) == history
        assert inundation_updates(master) == generations

        _write(delivery, [good, _feature(81, 99, {**extra, field: valid})])
        result = load(source, master)
        assert (result.imported, result.skipped, result.errors) == (1, 1, [])
        assert len(import_history(folder)) == 2
        assert QgsVectorLayer(str(master), hazard, "ogr").featureCount() == 3
        assert load(source, master).skipped == 2
