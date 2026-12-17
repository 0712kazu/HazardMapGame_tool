from qgis.core import QgsFeature, QgsProject, QgsVectorLayer

from scoring.qgis_layer import GAME_SCORES_STALE, OUTPUT_FIELDS
from ui.main_window import MainWindow


def _layer_with_existing_scores():
    layer = QgsVectorLayer(
        "Polygon?crs=EPSG:3857"
        "&field=flood:double"
        "&field=sediment:double"
        "&field=slope:double"
        "&field=tsunami:double"
        "&field=t_flood:integer"
        "&field=t_sediment:integer"
        "&field=t_slope:integer"
        "&field=t_tsunami:integer",
        "mesh_score",
        "memory",
    )
    rows = [
        [0, 10, 20, 30, 6, 5, 4, 3],
        [100, 20, 30, 40, 6, 5, 4, 3],
    ]
    features = []
    for row in rows:
        feature = QgsFeature(layer.fields())
        feature.setAttributes(row)
        features.append(feature)
    success, _ = layer.dataProvider().addFeatures(features)
    assert success
    return layer


def test_recalculation_target_selector_is_available():
    window = MainWindow()
    selector = window.hmg_data_classifier.recalculation_target

    assert [selector.itemData(index) for index in range(selector.count())] == [
        "all",
        "kozui",
        "sediments",
        "slope",
        "tsunami",
        "earthquake",
    ]


def test_only_selected_hazard_rank_is_recalculated():
    window = MainWindow()
    classifier = window.hmg_data_classifier
    layer = _layer_with_existing_scores()

    updated = classifier._calculate_ui_score(layer, "", ["kozui"])
    rows = list(layer.getFeatures())

    assert updated == ["t_flood"]
    assert [row["t_flood"] for row in rows] == [0, 5]
    assert [row["t_sediment"] for row in rows] == [5, 5]
    assert [row["t_slope"] for row in rows] == [4, 4]
    assert [row["t_tsunami"] for row in rows] == [3, 3]


def test_scoring_mode_keeps_pdf_total_separate_from_game_scores(monkeypatch):
    window = MainWindow()
    classifier = window.hmg_data_classifier
    exporter = window.pdf_exporter
    layer = _layer_with_existing_scores()
    project = QgsProject.instance()
    existing_ids = set(project.mapLayers())
    project.addMapLayer(layer)
    monkeypatch.setattr("ui.hmg_data_classifier.QMessageBox.information", lambda *args: None)
    try:
        window.mesh_score_layer_combobox.setLayer(layer)
        classifier.recalculation_target.setCurrentIndex(1)
        assert classifier.normal_mode.isChecked()
        assert exporter.export_data_button.isHidden()

        classifier._set_classified_hazard_score()
        assert [row["hazard"] for row in layer.getFeatures()] == [12, 17]
        assert exporter._check_hazard_fields(layer) == []
        assert set(layer.fields().names()).isdisjoint({"A31", "A33", "A40", "HZD"})

        classifier.game_mode.setChecked(True)
        assert not exporter.export_data_button.isHidden()
        classifier.hzd_multiplier.setValue(2)
        classifier._set_classified_hazard_score()
        assert [(row["t_tsunami"], row["A40"], row["HZD"]) for row in layer.getFeatures()] == [
            (3, 3, 18), (3, 3, 28),
        ]
        answer = exporter._total_hazard_score(layer)
        assert [row["hazard"] for row in answer.getFeatures()] == [12, 17]
        assert "HZD" not in answer.fields().names()
        window.checkBox_hmg06.setChecked(False)
        assert [row["hazard"] for row in exporter._total_hazard_score(layer).getFeatures()] == [8, 13]
        window.checkBox_hmg06.setChecked(True)

        classifier.normal_mode.setChecked(True)
        assert not layer.labelsEnabled()
        window.checkBox_hmg06.setChecked(False)
        classifier._set_classified_hazard_score()
        assert [row["hazard"] for row in layer.getFeatures()] == [8, 13]
        assert set(layer.fields().names()).isdisjoint(OUTPUT_FIELDS.values())
        classifier.game_mode.setChecked(True)
        classifier._set_classified_hazard_score()
        assert not layer.customProperty(GAME_SCORES_STALE, False)
        assert classifier.hzd_multiplier.value() == 2
    finally:
        window.close()
        project.removeMapLayers(list(set(project.mapLayers()) - existing_ids))


def test_ordinary_earthquake_and_optional_hazards_are_isolated_from_game(monkeypatch):
    from qgis.core import QgsField
    from qgis.PyQt.QtCore import QVariant

    window = MainWindow()
    classifier = window.hmg_data_classifier
    exporter = window.pdf_exporter
    project = QgsProject.instance()
    previous = set(project.mapLayers())
    layer = _layer_with_existing_scores()
    optional = {"jisuberi": "landslip", "saigai": "disaster", "surge": "surge", "custom": "custom"}
    fields = ["quake", *optional.values()]
    assert layer.dataProvider().addAttributes([QgsField(name, QVariant.Double) for name in fields])
    layer.updateFields()
    assert layer.dataProvider().changeAttributeValues({
        f.id(): {layer.fields().indexFromName(name): value for name in fields}
        for f, value in zip(layer.getFeatures(), (0, 10))
    })
    project.addMapLayer(layer)
    monkeypatch.setattr("ui.hmg_data_classifier.QMessageBox.information", lambda *args: None)
    monkeypatch.setattr("ui.hmg_data_classifier.ensure_hmg_basemaps", lambda: None)

    def game_scores():
        classifier.game_mode.setChecked(True)
        assert classifier.recalculation_target.findData("earthquake") == -1
        assert window.checkBox_hmg07.isHidden()
        assert set(exporter.selected_rank_fields()) == base
        classifier.hzd_multiplier.setValue(2)
        classifier._set_classified_hazard_score()
        return [tuple(f[k] for k in ("A31", "A33", "A40", "HZD")) for f in layer.getFeatures()]

    base = {"t_slope", "t_sediment", "t_tsunami", "t_flood"}
    try:
        window.mesh_score_layer_combobox.setLayer(layer)
        assert set(exporter.selected_rank_fields()) == base | {"t_quake"}
        classifier._set_classified_hazard_score()
        assert not {f"t_{field}" for field in optional.values()}.intersection(layer.fields().names())
        assert [f["t_quake"] for f in layer.getFeatures()] == [0, 5]
        for f in layer.getFeatures():
            assert f["hazard"] == sum(f[k] for k in base) + f["t_quake"]
        before = game_scores()
        classifier.normal_mode.setChecked(True)
        for key, field in optional.items():
            check = classifier.optional_checks[key]
            check.setChecked(True)
            ranks = base | {"t_quake", f"t_{field}"}
            assert set(exporter.selected_rank_fields()) == ranks
            classifier._set_classified_hazard_score()
            for f in layer.getFeatures():
                assert f["hazard"] == sum(f[k] for k in ranks)
            check.setChecked(False)
        for check in classifier.optional_checks.values():
            check.setChecked(True)
        assert game_scores() == before
    finally:
        window.close()
        project.removeMapLayers(list(set(project.mapLayers()) - previous))
