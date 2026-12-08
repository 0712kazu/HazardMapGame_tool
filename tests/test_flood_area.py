import pytest
from qgis.core import QgsFeature, QgsGeometry, QgsProject, QgsRectangle, QgsVectorFileWriter, QgsVectorLayer

from converter.flood_area import (
    CACHE_TILE_SIZE,
    CELL_SIZE,
    apportioned_depths,
    apportioned_tile_depths,
    history_revision,
    load_or_build_tile,
    maximum_depth_areas,
    tiles_for_extent,
    volume_cells,
)


def _rectangles(field, rows):
    layer = QgsVectorLayer(f"Polygon?crs=EPSG:3857&field={field}:double", "test_rectangles", "memory")
    features = []
    for bounds, value in rows:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(*bounds)))
        feature.setAttributes([value])
        features.append(feature)
    assert layer.dataProvider().addFeatures(features)[0]
    layer.updateExtents()
    return layer


def test_cell_uses_highest_historical_depth_and_ignores_zero(qgis_app):
    history = _rectangles("depth", [
        ((0, 0, 10, 20), 2), ((0, 0, 5, 20), 3.6), ((20, 0, 40, 20), 0),
    ])
    cells = volume_cells(maximum_depth_areas(history), QgsRectangle(0, 0, 40, 20))
    assert cells.featureCount() == 1
    cell = next(cells.getFeatures())
    assert cell["wet_area"] == pytest.approx(200)
    assert cell["volume"] == pytest.approx(560)
    assert cell.geometry().boundingBox() == QgsRectangle(0, 0, 10, 20)


def test_volume_is_split_by_wet_area_and_dry_neighbor_stays_zero(qgis_app):
    history = _rectangles("depth", [((0, 0, 10, 20), 2)])
    cells = volume_cells(maximum_depth_areas(history), QgsRectangle(0, 0, 20, 20))
    mesh = _rectangles("id", [
        ((0, 0, 5, 20), 1), ((5, 0, 10, 20), 2), ((10, 0, 20, 20), 3),
    ])
    results = apportioned_depths(cells, mesh)
    assert [results[f.id()] for f in mesh.getFeatures()] == [0.5, 0.5, 0.0]


def test_empty_flood_history_still_materializes_zero_risk(qgis_app):
    history = _rectangles("depth", [])
    cells = volume_cells(maximum_depth_areas(history), QgsRectangle(0, 0, 20, 20))
    mesh = _rectangles("id", [((0, 0, 20, 20), 1)])
    assert cells.featureCount() == 0
    assert list(apportioned_depths(cells, mesh).values()) == [0.0]


def test_depth_uses_history_without_prioritizing_edition(qgis_app):
    from qgis.PyQt.QtCore import QMetaType
    from qgis.core import QgsField

    history = _rectangles("depth", [
        ((0, 0, 20, 20), 5), ((0, 0, 10, 20), 2), ((0, 0, 5, 20), 0),
        ((15, 0, 20, 20), 9), ((20, 0, 40, 20), 7),
    ])
    assert history.dataProvider().addAttributes([QgsField("edition", QMetaType.Type.Int)])
    history.updateFields()
    years = [2021, 2023, 2024, None, 2021]
    assert history.dataProvider().changeAttributeValues({
        feature.id(): {1: year} for feature, year in zip(history.getFeatures(), years)
    })
    depths = maximum_depth_areas(history)
    assert {(f["depth"], f.geometry().area()) for f in depths.getFeatures()} == {
        (5, 300), (7, 400), (9, 100),
    }
    cells = volume_cells(depths, QgsRectangle(0, 0, 40, 20))
    assert {f["cell_x"]: f["volume"] for f in cells.getFeatures()} == pytest.approx({0: 2400, 1: 2800})


def test_fixed_tiles_keep_whole_cells_and_match_unsplit_risk(qgis_app):
    assert CACHE_TILE_SIZE % CELL_SIZE == 0
    extent = QgsRectangle(-20, 0, 20, 20)
    tiles = list(tiles_for_extent(extent))
    assert [key for key, _ in tiles] == [(-1, 0), (0, 0)]
    assert list(tiles_for_extent(QgsRectangle(-20, 0, 0, 20))) == tiles[:1]
    history = _rectangles("depth", [((-15, 0, 5, 20), 1), ((-5, 0, 15, 20), 3)])
    whole = volume_cells(maximum_depth_areas(history), extent)
    sections = [(tile, volume_cells(maximum_depth_areas(history, tile), tile)) for _, tile in tiles]
    keys = [(cell["cell_x"], cell["cell_y"]) for _, layer in sections for cell in layer.getFeatures()]
    assert sorted(keys) == [(-1, 0), (0, 0)]
    mesh = _rectangles("id", [((-20, 0, 5, 20), 1), ((5, 0, 20, 20), 2), ((20, 0, 40, 20), 3)])
    assert apportioned_tile_depths(sections, mesh) == pytest.approx(apportioned_depths(whole, mesh))


def test_fixed_tiles_rebuild_only_where_history_changed(qgis_app, tmp_path, monkeypatch):
    path = tmp_path / "history.gpkg"
    input_layer = _rectangles("depth", [((-20, 0, 0, 20), 1), ((0, 0, 20, 20), 2)])
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    saved = QgsVectorFileWriter.writeAsVectorFormatV3(input_layer, str(path), QgsProject.instance().transformContext(), options)
    assert saved[0] == QgsVectorFileWriter.NoError
    history = QgsVectorLayer(str(path), "history", "ogr")
    built = []

    def build(tile):
        built.append(tile.xMinimum())
        depths = maximum_depth_areas(history, tile)
        return volume_cells(depths, tile), depths

    def read(extent):
        revision = history_revision(history)
        return [
            load_or_build_tile(tmp_path / f"{col}_{row}", history, tile, revision, build)[0]
            for (col, row), tile in tiles_for_extent(extent)
        ]

    read(QgsRectangle(-20, 0, 20, 20))
    read(QgsRectangle(-10, 0, 30, 20))
    assert built == [-CACHE_TILE_SIZE, 0]

    old_revision = history_revision(history)
    feature = next(row for row in history.getFeatures() if row["depth"] == 2)
    field = history.fields().lookupField("depth")
    assert history.dataProvider().changeAttributeValues({feature.id(): {field: 4}})
    assert history_revision(history) != old_revision
    left, right = read(QgsRectangle(-20, 0, 20, 20))
    assert built == [-CACHE_TILE_SIZE, 0, 0]
    assert [next(layer.getFeatures())["volume"] for layer in (left, right)] == [400, 1600]

    monkeypatch.setattr("converter.flood_area.CACHE_VERSION", "changed-format")
    read(QgsRectangle(-20, 0, 20, 20))
    assert built == [-CACHE_TILE_SIZE, 0, 0, -CACHE_TILE_SIZE, 0]
