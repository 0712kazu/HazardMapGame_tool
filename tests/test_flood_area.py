import pytest
from qgis.core import QgsFeature, QgsGeometry, QgsRectangle, QgsVectorLayer

from converter.flood_area import apportioned_depths, maximum_depth_areas, volume_cells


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


def test_newest_edition_overrides_deeper_older_and_undated_areas(qgis_app):
    from qgis.PyQt.QtCore import QMetaType
    from qgis.core import QgsField

    history = _rectangles("depth", [
        ((0, 0, 20, 20), 9), ((0, 0, 20, 20), 5),
        ((0, 0, 10, 20), 2), ((0, 0, 5, 20), 0), ((20, 0, 40, 20), 7),
    ])
    assert history.dataProvider().addAttributes([QgsField("edition", QMetaType.Type.Int)])
    history.updateFields()
    years = [None, 2021, 2023, 2024, None]
    assert history.dataProvider().changeAttributeValues({
        feature.id(): {1: year} for feature, year in zip(history.getFeatures(), years)
    })
    depths = maximum_depth_areas(history, "edition")
    assert {(f["depth"], f.geometry().area()) for f in depths.getFeatures()} == {
        (2, 100), (5, 200), (7, 400),
    }
    cells = volume_cells(depths, QgsRectangle(0, 0, 40, 20))
    dry = _rectangles("id", [((0, 0, 5, 20), 1)])
    assert list(apportioned_depths(cells, dry).values()) == [0.0]
