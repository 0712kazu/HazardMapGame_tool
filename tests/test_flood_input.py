import pytest
from qgis.core import (
    NULL, QgsFeature, QgsGeometry, QgsProject, QgsVectorLayer, QgsVirtualLayerDefinition,
)

from converter.inundation_categories import UnknownInundationCategoryError
from converter.seamless2hmg import _make_depth_sql


def _flood_layer(fields, rows):
    uri = "Polygon?crs=EPSG:4326" + "".join(f"&field={name}:string" for name in fields)
    layer = QgsVectorLayer(uri, "flood_test_source", "memory")
    for row in rows:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromWkt("POLYGON ((0 0, 1 0, 1 1, 0 0))"))
        feature.setAttributes(list(row))
        assert layer.dataProvider().addFeatures([feature])[0]
    return layer


def _depth_values(layer):
    project = QgsProject.instance()
    project.addMapLayer(layer, False)
    try:
        definition = QgsVirtualLayerDefinition()
        definition.addSource(layer.name(), layer.id())
        definition.setQuery(_make_depth_sql(layer))
        depth = QgsVectorLayer(definition.toString(), "depth", "virtual")
        assert depth.isValid(), depth.error().summary()
        return [feature["depth"] for feature in depth.getFeatures()]
    finally:
        project.removeMapLayer(layer.id())


def test_public_fields_keep_fractional_depth_after_an_integer_first_row(qgis_app):
    layer = _flood_layer(
        ("A31a_201", "A31a_205", "A31a_301"),
        [("8303080418", "2", "99"), ("8303080419", "1", "99"),
         ("8303080420", "3", "99"), ("8303080421", "0", "99")],
    )
    assert _depth_values(layer) == [2.0, 0.2, 3.6, 0.0]


def test_combined_old_and_river_schemas_use_the_right_field(qgis_app):
    layer = _flood_layer(
        ("A31_001", "A31_201", "A31_205", "A31_206"),
        [("11", None, None, None), (None, "3", None, None),
         (None, "8303080418", "1", None), (None, "8303080419", None, "2025")],
    )
    values = _depth_values(layer)
    assert values[:3] == [0.2, 3.6, 0.2]
    assert values[3] == NULL


def test_unknown_depth_still_stops_and_reports_the_depth_field(qgis_app):
    layer = _flood_layer(("A31a_201", "A31a_205"), [("8303080418", "99")])
    with pytest.raises(UnknownInundationCategoryError, match="A31a_205"):
        _make_depth_sql(layer)
