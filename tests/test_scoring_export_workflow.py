from pathlib import Path
from types import SimpleNamespace

from qgis.PyQt.QtCore import QMetaType
from qgis.core import (
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsPointXY,
    QgsProject,
    QgsRectangle,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgsMessageBar

from converter.mesh_score_classifier import calculate_tcg_score, ranks_for_hazard
from converter.seamless2hmg import seamless2hmg_tokyo_surge, seamless2hmg_tsunami, tokyo_bay_surge_source
from output.game_data_exporter import GAME_FIELDS, export_game_data, export_processing_data
from scoring.classification import classify_standard_deviation_ranks, classify_tcg_ranks
from scoring.qgis_layer import OUTPUT_FIELDS, calculate_hazard_total, calculate_layer_scores
from ui.hmg_data_classifier import HMGDataClassifier


def _square(x):
    return QgsGeometry.fromPolygonXY(
        [
            [
                QgsPointXY(x, 0),
                QgsPointXY(x + 100, 0),
                QgsPointXY(x + 100, 100),
                QgsPointXY(x, 100),
                QgsPointXY(x, 0),
            ]
        ]
    )


def _scoring_layer():
    layer = QgsVectorLayer("Polygon?crs=EPSG:3857", "mesh_score", "memory")
    layer.dataProvider().addAttributes(
        [
            QgsField("id", QMetaType.Type.Int),
            QgsField("land_rate", QMetaType.Type.Double),
            QgsField("t_flood", QMetaType.Type.Int),
            QgsField("t_sediment", QMetaType.Type.Int),
            QgsField("t_slope", QMetaType.Type.Int),
            QgsField("t_tsunami", QMetaType.Type.Int),
        ]
    )
    layer.updateFields()
    rows = [
        (1, 0.11, 0, 0, 0, 0),
        (2, 0.50, 1, 1, 0, 1),
        (3, 1.00, 3, 0, 4, 2),
        (4, 0.75, 6, 6, 6, 6),
    ]
    features = []
    for index, row in enumerate(rows):
        feature = QgsFeature(layer.fields())
        feature.setGeometry(_square(index * 100))
        feature.setAttributes(list(row))
        features.append(feature)
    success, _ = layer.dataProvider().addFeatures(features)
    assert success
    return layer


def test_scoring_recalculation_and_game_export_are_consistent(tmp_path):
    layer = _scoring_layer()

    initial = calculate_layer_scores(layer)
    initial_rows = list(layer.getFeatures())
    initial_non_flood = [
        (feature["t_sediment"], feature["t_slope"], feature["t_tsunami"])
        for feature in initial_rows
    ]

    assert initial.maximum_a33 == 6
    # 既に目標15点を超える場合は縮小せず、16点以上を許容する。
    assert initial.maximum_hzd == 18
    assert initial_rows[0]["HZD"] == 0
    assert initial.score_summary.fields["HZD"].zero_count == 1

    assert layer.startEditing()
    flood_index = layer.fields().indexFromName("t_flood")
    assert layer.changeAttributeValue(initial_rows[1].id(), flood_index, 4)
    assert layer.commitChanges()

    recalculated = calculate_layer_scores(
        layer, hzd_multiplier=initial.hzd_multiplier
    )
    recalculated_rows = list(layer.getFeatures())

    assert recalculated.hzd_multiplier == initial.hzd_multiplier
    assert [
        (feature["t_sediment"], feature["t_slope"], feature["t_tsunami"])
        for feature in recalculated_rows
    ] == initial_non_flood
    assert recalculated_rows[0]["HZD"] == 0

    result = export_game_data(layer, str(tmp_path), "通し検証")
    assert Path(result.processing_gpkg_path).exists()
    assert Path(result.game_geojson_path) == tmp_path / "通し検証_saigaiboueitai.json"
    assert Path(result.game_geojson_path).is_file()

    game_layer = QgsVectorLayer(result.game_geojson_path, "game", "ogr")
    assert game_layer.isValid()
    assert game_layer.featureCount() == 4
    assert tuple(game_layer.fields().names()) == GAME_FIELDS
    assert QgsWkbTypes.isMultiType(game_layer.wkbType())
    assert game_layer.crs().authid() == "EPSG:4326"


def test_ordinary_export_preserves_hazard_total_without_game_fields(tmp_path):
    layer = _scoring_layer()
    calculate_layer_scores(layer, hzd_multiplier=2)
    calculate_hazard_total(layer, ["t_flood"])

    path = export_processing_data(layer, str(tmp_path), "通常版", ["t_flood", "t_tsunami"])
    ordinary = QgsVectorLayer(path, "ordinary", "ogr")
    assert ordinary.isValid()
    assert [row["hazard"] for row in ordinary.getFeatures()] == [0, 2, 5, 12]
    assert set(ordinary.fields().names()).isdisjoint(OUTPUT_FIELDS.values())
    assert [row["hazard"] for row in layer.getFeatures()] == [0, 1, 3, 6]
    assert "HZD" in layer.fields().names()
    assert not list(tmp_path.glob("*_saigaiboueitai.*"))


def _coastal_features(surge_values):
    layer = QgsVectorLayer("Polygon?field=tsunami:double&field=tokyo_surge:double", "coast", "memory")
    features = []
    for value in surge_values:
        feature = QgsFeature(layer.fields())
        feature.setAttributes([0.0, value])
        features.append(feature)
    return features


def test_tokyo_surge_geometry_roundoff_gets_equal_ranks_without_changing_risk():
    # Windows QGIS 3.44.16 returned these two values for equal inundation volumes.
    values = [1943.9999997913837, 1943.999999731779, 0.0, 0.0]
    features = _coastal_features(values)
    assert ranks_for_hazard(features, "tsunami", classify_tcg_ranks) == [5, 5, 0, 0]
    assert ranks_for_hazard(features, "tsunami", classify_standard_deviation_ranks) == [1, 1, 0, 0]
    assert [feature["tokyo_surge"] for feature in features] == values


def test_tokyo_surge_keeps_distinct_risks_and_does_not_merge_positive_with_zero():
    features = _coastal_features([1944.0, 0.0, 1943.99999, 0.0])
    assert ranks_for_hazard(features, "tsunami", classify_tcg_ranks) == [5, 0, 3, 0]
    assert ranks_for_hazard(features, "tsunami", classify_standard_deviation_ranks) == [5, 0, 1, 0]
    features = _coastal_features([0.0, 1e-13])
    assert ranks_for_hazard(features, "tsunami", classify_tcg_ranks) == [0, 5]


def test_tokyo_surge_only_adjusts_mixed_meshes_and_a40_matches_t_tsunami(tmp_path):
    west, south = 15_571_000, 4_250_000

    def polygons(fields, rows):
        uri = "Polygon?crs=EPSG:3857" + "".join(f"&field={field}" for field in fields)
        layer = QgsVectorLayer(uri, "test_coastal", "memory")
        features = []
        for rect, attributes in rows:
            feature = QgsFeature(layer.fields())
            feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(*rect)))
            feature.setAttributes(attributes)
            features.append(feature)
        assert layer.dataProvider().addFeatures(features)[0]
        layer.updateExtents()
        return layer

    def history(name, fields, rows):
        path = str(tmp_path / f"{name}.gpkg")
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        result = QgsVectorFileWriter.writeAsVectorFormatV3(
            polygons(fields, rows), path, QgsProject.instance().transformContext(), options,
        )
        assert result[0] == QgsVectorFileWriter.NoError
        return QgsVectorLayer(path, name, "ogr")

    def strips(values, bottom, code, depth):
        return [
            ((west + i * 100, south + bottom, west + i * 100 + value * 10, south + bottom + 40), [code, depth])
            for i, value in enumerate(values) if value
        ]

    frame = polygons([], [((west, south, west + 700, south + 100), [])])
    meshes = polygons(["id:integer", "land_rate:double", "flood:double", "sediment:double", "slope:double"], [
        ((west + i * 100, south, west + (i + 1) * 100, south + 100), [i + 1, 1, 0, 0, 0])
        for i in range(7)
    ])
    # Scoring accepts Tokyo surge and both Chiba and Kanagawa tsunami.
    surge = history("surge", ["A49_002:string", "A49_003:string"],
                    strips([0, 3, 6, 7, 9, 1, 0], 50, "13", "1m以上3m未満")
                    + strips([0, 0, 0, 0, 0, 0, 9], 50, "14", "1m以上3m未満"))
    tsunami = history("tsunami", ["A40_002:string", "A40_003:string"],
                      strips([1, 3, 6, 0, 0, 0, 0], 0, "12", "1m以上 ～ 3m未満")
                      + strips([0, 0, 0, 7, 9, 0, 0], 0, "14", "1m以上 ～ 3m未満")
                      + strips([0, 0, 0, 0, 0, 0, 9], 0, "13", "1m以上 ～ 3m未満"))

    bar = QgsMessageBar()
    iface = SimpleNamespace(messageBar=lambda: bar)
    tokyo = tokyo_bay_surge_source(surge, frame)
    assert tokyo is not None
    project = QgsProject.instance()
    existing_ids = set(project.mapLayers())
    try:
        meshes = seamless2hmg_tokyo_surge(tokyo, meshes, frame, iface)
        meshes = seamless2hmg_tsunami(tsunami, meshes, frame, iface, use_tokyo_surge=True)
        calculate_tcg_score(meshes, "")
        expected = {1: 1, 2: 3, 3: 4, 4: 5, 5: 6, 6: 1, 7: 0}
        assert {row["id"]: row["t_tsunami"] for row in meshes.getFeatures()} == expected
        classifier = HMGDataClassifier.__new__(HMGDataClassifier)
        classifier.main = SimpleNamespace(
            radiobutton_stdev_tsunami=SimpleNamespace(isChecked=lambda: False),
            radiobutton_tcg_tsunami=SimpleNamespace(isChecked=lambda: True),
            classif_nbmax_tsunami=SimpleNamespace(value=lambda: 6),
        )
        assert classifier._calculate_ui_score(meshes, "", ["tsunami"]) == ["t_tsunami"]
        assert {row["id"]: row["t_tsunami"] for row in meshes.getFeatures()} == expected
        calculate_layer_scores(meshes, hzd_multiplier=1)
        assert {row["id"]: row["A40"] for row in meshes.getFeatures()} == expected
    finally:
        project.removeMapLayers(list(set(project.mapLayers()) - existing_ids))


def test_hzd_multiplier_display_rounding_does_not_change_scores(plugin):
    from unittest.mock import patch

    layer = _scoring_layer()
    last = next(f for f in layer.getFeatures() if f["id"] == 4)
    changes = {layer.fields().indexFromName(field): value for field, value in
               (("t_flood", 3), ("t_sediment", 4), ("t_slope", 0), ("t_tsunami", 4))}
    assert layer.dataProvider().changeAttributeValues({last.id(): changes})
    classifier = plugin.main_window.hmg_data_classifier
    classifier.hzd_target_maximum.setValue(15)
    with patch("ui.hmg_data_classifier.ensure_hmg_basemaps"), patch(
        "ui.hmg_data_classifier.configure_hmg_layer_tree"
    ):
        initial = classifier._calculate_game_scores(layer, recalculate_multiplier=True)
        assert initial.hzd_multiplier == 15 / 11
        assert classifier.hzd_multiplier.value() == 1.364
        repeated = classifier._calculate_game_scores(layer)
        assert repeated.hzd_multiplier == initial.hzd_multiplier
        assert repeated.maximum_hzd == initial.maximum_hzd == 15
        classifier.hzd_multiplier.setValue(1.375)
        assert classifier._calculate_game_scores(layer).maximum_hzd == 16
