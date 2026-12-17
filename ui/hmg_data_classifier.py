from collections import Counter
from functools import partial
from pathlib import Path
import sqlite3

from qgis.PyQt.QtCore import QSignalBlocker, QTimer, QVariant
from qgis.PyQt.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QCheckBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QSpinBox,
    QWidget,
)
from qgis.core import (
    QgsVectorLayer,
    QgsProject,
    QgsMapLayerProxyModel,
    QgsField,
    QgsFeatureRequest,
)

from qgis.utils import iface
from converter.mesh_score_classifier import (
    get_color_from_range,
    ranks_for_hazard,
)

import constants
from hmg_utils import (
    HMG_FRAME_ID,
    add_to_map, configure_hmg_layer_tree, ensure_hmg_basemaps,
    hmg_hazard_view, is_hmg_layer, style_hmg_rank_layer, style_hmg_score_layer,
)
from modules import pyqtgraph as pg
from output.map_package import read_map_package, save_map_package
from scoring.qgis_layer import (
    GAME_SCORES_STALE,
    ORDINARY_RANK_FIELDS,
    OUTPUT_FIELDS,
    LayerScoringError,
    calculate_hazard_total,
    calculate_layer_scores,
    ordinary_scoring_layer,
)
from scoring.score_summary import format_score_summary
from scoring.classification import (
    classify_standard_deviation_ranks,
    classify_tcg_ranks,
)


class HMGDataClassifier:
    def __init__(self, main: QDialog):
        self.plot_widget = None
        self.preview_hazard = None
        self.preview_layer_id = None
        self.preview_source_id = None
        self.main = main
        self.canvas = iface.mapCanvas()

        # Target mesh layer にする
        self.main.mesh_score_layer_combobox.setFilters(
            QgsMapLayerProxyModel.PolygonLayer
        )

        if len(QgsProject.instance().mapLayersByName("mesh_score")) > 0:
            self.main.mesh_score_layer_combobox.setLayer(
                QgsProject.instance().mapLayersByName("mesh_score")[0]
            )

        # ラムダ式でもconnectできる
        self.main.pushButton_cancel_3.clicked.connect(lambda: self.main.close())
        self.main.pushButton_classify.clicked.connect(self._set_classified_hazard_score)
        self.main.pushButton_save_hmg_map.clicked.connect(self._save_hmg_map)
        self.main.pushButton_open_hmg_map.clicked.connect(self._open_hmg_map)

        self._hzd_multiplier_value = None
        self._add_ordinary_controls()
        self._add_game_score_controls()

        self.main.finished.connect(self._close_score_preview)
        self.main.mesh_score_layer_combobox.layerChanged.connect(self._schedule_preview_close)
        for hazard in (*constants.ORDINARY_HAZARDS, *constants.OPTIONAL_HAZARDS):
            show_graph_button = getattr(self.main, f"classif_showgraph_{hazard}")
            show_graph_button.setText("点数プレビュー")
            show_graph_button.clicked.connect(partial(self._show_score_preview, hazard))
            getattr(self.main, f"label_classif_max_{hazard}").setText("最大ランク")

            rank_limit = getattr(self.main, f"classif_nbmax_{hazard}")
            rank_limit.setRange(1, 10)
            rank_limit.setValue(6)
            rank_limit.valueChanged.connect(partial(self._refresh_open_preview, hazard))

            for method in ("stdev", "tcg"):
                button = getattr(self.main, f"radiobutton_{method}_{hazard}")
                button.clicked.connect(partial(self._refresh_open_preview, hazard))
            getattr(self.main, f"radiobutton_tcg_{hazard}").setChecked(True)

        self.game_mode.toggled.connect(self._refresh_hazards)
        self._refresh_hazards()

    def _add_ordinary_controls(self):
        layout = self.main.scrollAreaWidgetContents.layout()
        self.more = QPushButton("▶ その他の災害", self.main)
        self.more.setCheckable(True)
        self.more.setAutoDefault(False)
        options = QWidget(self.main)
        row = QHBoxLayout(options)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.more)
        self.optional_checks = {}
        for key, (label, _) in constants.OPTIONAL_HAZARDS.items():
            check = QCheckBox(label, options)
            check.setObjectName(f"checkBox_process_{key}")
            check.setToolTip("選択後に「リスク値を計算」を押してください。")
            check.hide()
            row.addWidget(check)
            self.more.toggled.connect(check.setVisible)
            check.toggled.connect(self._refresh_hazards)
            self.optional_checks[key] = check
        row.addStretch()
        self.more.toggled.connect(self._update_optional_title)
        layout.addWidget(options, 1, 0)
        self.options = options
        self.main.custom_hmg_fieldname.setText(constants.field_custom)
        self.main.custom_hmg_fieldname.setReadOnly(True)
        self.main.btn_custom_calc_sumsurf.setChecked(True)
        self.extra_rows = {}
        grid = self.main.gridLayout_classifwidget
        labels = {"earthquake": "地震", **{k: v[0] for k, v in constants.OPTIONAL_HAZARDS.items()}}
        for key, label in labels.items():
            group = QButtonGroup(self.main)
            controls = {
                "label_classif_title": QLabel(label),
                "radiobutton_tcg": QRadioButton("TCG方式"),
                "radiobutton_stdev": QRadioButton("標準偏差"),
                "label_classif_max": QLabel("最大ランク"),
                "classif_nbmax": QSpinBox(),
                "classif_showgraph": QPushButton("点数プレビュー"),
            }
            group.addButton(controls["radiobutton_tcg"])
            group.addButton(controls["radiobutton_stdev"])
            index = grid.rowCount()
            for col, (prefix, widget) in enumerate(controls.items()):
                name = f"{prefix}_{key}"
                widget.setObjectName(name)
                setattr(self.main, name, widget)
                grid.addWidget(widget, index, col)
            self.extra_rows[key] = list(controls.values())

    def _update_optional_title(self):
        arrow = "▼" if self.more.isChecked() else "▶"
        count = sum(c.isChecked() for c in self.optional_checks.values())
        self.more.setText(f"{arrow} その他の災害" + (f"（{count}件）" if count else ""))

    def active_hazards(self):
        if self.game_mode.isChecked():
            return constants.GAME_HAZARDS
        return (*constants.ORDINARY_HAZARDS,
                *(key for key, check in self.optional_checks.items() if check.isChecked()))

    def _refresh_hazards(self):
        active = self.active_hazards()
        self._update_optional_title()
        self.options.setVisible(not self.game_mode.isChecked())
        self.main.groupBox_score_custom.setVisible("custom" in active)
        for key, widgets in self.extra_rows.items():
            for widget in widgets:
                widget.setVisible(key in active)
        if self.preview_hazard and self.preview_hazard not in active:
            self._close_score_preview()
        selector = self.recalculation_target
        previous = selector.currentData()
        selector.clear()
        selector.addItem("全災害（初回・一括）", "all")
        for key in active:
            label = getattr(self.main, f"label_classif_title_{key}").text()
            selector.addItem(label.split("（")[0] + "のみ", key)
        selector.setCurrentIndex(max(0, selector.findData(previous)))

    def _add_game_score_controls(self):
        """点数モードと再計算対象を実行ボタンの上に配置する。"""

        score_layout = self.main.scrollAreaWidgetContents.layout()
        mode = QWidget(self.main)
        mode_layout = QHBoxLayout(mode)
        mode_layout.setContentsMargins(0, 0, 0, 0)
        self.normal_mode = QRadioButton("通常版", mode)
        self.normal_mode.setObjectName("radioButton_normal_scoring")
        self.game_mode = QRadioButton("守れ！サイガイ防衛隊", mode)
        self.game_mode.setObjectName("radioButton_saigaiboueitai_scoring")
        mode_layout.addWidget(self.normal_mode)
        mode_layout.addWidget(self.game_mode)
        self.normal_mode.setChecked(True)
        self.game_mode.toggled.connect(self._update_visible_total)

        ordinary = QWidget(self.main)
        ordinary_layout = QGridLayout(ordinary)
        ordinary_layout.setContentsMargins(0, 0, 0, 0)
        ordinary_layout.addWidget(QLabel("合計する災害", ordinary), 0, 0)
        self.ordinary_hazard_checks = {}
        pages = (
            ("flood", "洪水", "hmg09"), ("sediment", "土砂災害", "hmg10"),
            ("slope", "傾斜度", "hmg06"), ("tsunami", "津波", "hmg11"),
            ("quake", "地震", "hmg07"),
            *((getattr(constants, f"field_{key}"), label, page)
              for key, (label, page) in constants.OPTIONAL_HAZARDS.items()),
        )
        for index, (field, label, page) in enumerate(pages):
            pdf_checkbox = getattr(self.main, f"checkBox_{page}")
            checkbox = QCheckBox(label, ordinary)
            checkbox.setObjectName(f"checkBox_total_{field}")
            checkbox.setToolTip("PDF出力画面の災害選択と共通です")
            checkbox.setChecked(pdf_checkbox.isChecked())
            checkbox.toggled.connect(pdf_checkbox.setChecked)
            pdf_checkbox.toggled.connect(checkbox.setChecked)
            ordinary_layout.addWidget(checkbox, index // 5, 1 + index % 5)
            self.ordinary_hazard_checks[page] = checkbox
        ordinary_layout.setColumnStretch(6, 1)
        self.normal_mode.toggled.connect(ordinary.setVisible)
        score_layout.addWidget(ordinary, 5, 0)

        self.recalculation_target = QComboBox(self.main)
        self.recalculation_target.setObjectName("recalculation_target")
        self.hzd_target_maximum = QSpinBox(self.main)
        self.hzd_target_maximum.setObjectName("hzd_target_maximum")
        self.hzd_target_maximum.setRange(1, 999)
        self.hzd_target_maximum.setValue(15)

        self.hzd_multiplier = QDoubleSpinBox(self.main)
        self.hzd_multiplier.setObjectName("hzd_multiplier")
        self.hzd_multiplier.setRange(0.01, 100.0)
        self.hzd_multiplier.setDecimals(3)
        self.hzd_multiplier.setSingleStep(0.05)
        self.hzd_multiplier.setValue(1.0)
        self.hzd_multiplier.valueChanged.connect(self._hzd_multiplier_changed)

        self.recalculate_multiplier_button = QPushButton(
            "目標点から倍率を再計算", self.main
        )
        self.recalculate_multiplier_button.setObjectName(
            "pushButton_recalculate_multiplier"
        )
        self.recalculate_multiplier_button.clicked.connect(
            self._recalculate_hzd_multiplier
        )

        self.game_score_status = QLabel("未計算", self.main)
        self.game_score_status.setObjectName("label_game_score_status")

        settings = QWidget(self.main)
        settings_layout = QHBoxLayout(settings)
        settings_layout.setContentsMargins(0, 0, 0, 0)
        settings_layout.addWidget(QLabel("目標最高点", settings))
        settings_layout.addWidget(self.hzd_target_maximum)
        settings_layout.addWidget(QLabel("総合得点倍率", settings))
        settings_layout.addWidget(self.hzd_multiplier)
        settings_layout.addWidget(self.recalculate_multiplier_button)
        settings_layout.addWidget(self.game_score_status)
        self.game_mode.toggled.connect(settings.setVisible)
        settings.hide()

        mode_layout.addWidget(QLabel("再計算対象", mode))
        mode_layout.addWidget(self.recalculation_target)
        mode_layout.addStretch()
        score_layout.addWidget(mode, 0, 0)
        score_layout.addWidget(settings, 5, 0)
        self.main.pushButton_classify.setText("点数を計算／再計算")

    def _set_hzd_multiplier(self, value):
        # Keep the full calculated or stored value. The spin box rounds to 3 decimals.
        self._hzd_multiplier_value = value
        with QSignalBlocker(self.hzd_multiplier):
            self.hzd_multiplier.setValue(1.0 if value is None else value)

    def _update_game_score_status(self, result):
        self._set_hzd_multiplier(result.hzd_multiplier)

        status = (
            f"土砂・傾斜 最大: {result.maximum_a33} / "
            f"補正前: {result.maximum_base_hzd} / "
            f"総合得点: {result.maximum_hzd}"
        )
        hzd_summary = result.score_summary.fields["HZD"]
        status += f" / 総合得点0点: {hzd_summary.zero_count}件"
        if result.sediment_slope_overlap_count:
            status += (
                " / 警告: 土砂と傾斜の重複 "
                f"{result.sediment_slope_overlap_count}件"
            )
            self.game_score_status.setStyleSheet("color: #b54708;")
        else:
            self.game_score_status.setStyleSheet("")
        self.game_score_status.setText(status)

    def _calculate_game_scores(self, mesh_score_layer, recalculate_multiplier=False):
        result = calculate_layer_scores(
            mesh_score_layer,
            hzd_multiplier=None if recalculate_multiplier else self._hzd_multiplier_value,
            hzd_target_maximum=self.hzd_target_maximum.value(),
        )
        self._update_game_score_status(result)
        style_hmg_score_layer(mesh_score_layer, "HZD")
        ensure_hmg_basemaps()
        configure_hmg_layer_tree()
        return result

    def _update_visible_total(self, game_mode):
        score = self.main.mesh_score_layer_combobox.currentLayer()
        if score is None:
            return
        field = "HZD" if game_mode else constants.field_hazard_score
        score.setLabelsEnabled(
            score.customProperty("hmg/score-field", "") == field
            and (not game_mode or not score.customProperty(GAME_SCORES_STALE, False))
        )
        score.triggerRepaint()

    def _hzd_multiplier_changed(self, value):
        self._hzd_multiplier_value = value
        score = self.main.mesh_score_layer_combobox.currentLayer()
        if score is not None and "HZD" in score.fields().names():
            score.setCustomProperty(GAME_SCORES_STALE, True)
            self._update_visible_total(self.game_mode.isChecked())

    def _save_hmg_map(self):
        score = self.main.mesh_score_layer_combobox.currentLayer()
        if score is None or not (
            {"hazard", "HZD"}.intersection(score.fields().names())
            or any(field.startswith("t_") for field in score.fields().names())
        ):
            QMessageBox.information(self.main, "HMGマップを保存", "点数付きメッシュを選択してください。")
            return
        if self.game_mode.isChecked() and (
            not set(OUTPUT_FIELDS.values()).issubset(score.fields().names())
            or score.customProperty(GAME_SCORES_STALE, False)
        ):
            QMessageBox.information(self.main, "HMGマップを保存", "サイガイ防衛隊用の点数を計算／再計算してください。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self.main, "HMGマップを保存", "HMGマップ.gpkg", "GeoPackage (*.gpkg)",
        )
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"
            if Path(path).exists() and QMessageBox.question(
                self.main, "HMGマップを保存", f"「{Path(path).name}」を上書きしますか？",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
        try:
            if not self.game_mode.isChecked():
                rank_fields = self.main.pdf_exporter.selected_rank_fields()
                score = ordinary_scoring_layer(score, rank_fields)
                style_hmg_score_layer(score, constants.field_hazard_score)
            save_map_package(path, score)
        except (OSError, ValueError, sqlite3.Error, LayerScoringError) as error:
            QMessageBox.warning(self.main, "HMGマップを保存できません", str(error))
            return
        QMessageBox.information(self.main, "HMGマップを保存", f"保存しました。\n{path}")

    def _open_hmg_map(self):
        path, _ = QFileDialog.getOpenFileName(
            self.main, "HMGマップを開く", "", "GeoPackage (*.gpkg)",
        )
        if not path:
            return
        try:
            layers = read_map_package(path)
        except (OSError, ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self.main, "HMGマップを開けません", str(error))
            return
        project = QgsProject.instance()
        previous = [layer.id() for layer in project.mapLayers().values()
                    if is_hmg_layer(layer) and not layer.name().startswith("basemap_")]
        if previous and QMessageBox.question(
            self.main, "HMGマップを開く", "現在のHMGレイヤーを、保存したマップに入れ替えますか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        ) != QMessageBox.Yes:
            return
        project.removeMapLayers(previous)
        for layer in layers.values():
            # Keep the style and opacity stored in the package.
            project.addMapLayer(layer)
        score = layers["mesh_score"]
        if "waku" in layers:
            score.setCustomProperty(HMG_FRAME_ID, layers["waku"].id())
        for field in score.fields().names():
            if field.startswith("t_"):
                add_to_map(hmg_hazard_view(score, field[2:]), f"mesh_score_{field[2:]}")
        game_mode = score.customProperty("hmg/score-field", "") == "HZD"
        self.main.mesh_score_layer_combobox.setLayer(score)
        (self.game_mode if game_mode else self.normal_mode).setChecked(True)
        saved_ranks = score.customProperty(ORDINARY_RANK_FIELDS)
        if not game_mode and saved_ranks is not None:
            self.main.pdf_exporter.restore_rank_selection(saved_ranks)
        saved_multiplier = None
        if game_mode and "hzd_multiplier" in score.fields().names():
            feature = next(score.getFeatures(QgsFeatureRequest().setLimit(1)), None)
            if feature is not None and isinstance(feature["hzd_multiplier"], (float, int)):
                saved_multiplier = feature["hzd_multiplier"]
        self._set_hzd_multiplier(saved_multiplier)
        ensure_hmg_basemaps()
        configure_hmg_layer_tree()
        self.canvas.setExtent(layers.get("waku", score).extent())
        self.canvas.refresh()

    def _recalculate_hzd_multiplier(self):
        if not self.game_mode.isChecked():
            return
        mesh_score_layer = self.main.mesh_score_layer_combobox.currentLayer()
        if not mesh_score_layer:
            QMessageBox.information(
                None, "エラー", "点数を再計算するメッシュレイヤーを選択してください。"
            )
            return
        try:
            result = self._calculate_game_scores(
                mesh_score_layer, recalculate_multiplier=True
            )
        except LayerScoringError as error:
            QMessageBox.information(None, "エラー", str(error))
            return
        QMessageBox.information(
            None,
            "完了",
            "現在の点数分布から総合得点倍率を再計算しました。\n"
            f"倍率: {result.hzd_multiplier:.3f}",
        )

    def _refresh_open_preview(self, hazard, *_args):
        if self.preview_hazard == hazard:
            self._show_score_preview(hazard)

    def _close_score_preview(self, *_args):
        if self.plot_widget is not None:
            self.plot_widget.close()

    def _schedule_preview_close(self, *_args):
        QTimer.singleShot(0, self._close_preview_if_score_changed)

    def _close_preview_if_score_changed(self):
        score = self.main.mesh_score_layer_combobox.currentLayer()
        if self.preview_source_id is not None and (score is None or score.id() != self.preview_source_id):
            self._close_score_preview()

    def _handle_plot_close(self, event):
        self.plot_widget = None
        self.preview_hazard = None
        self.preview_source_id = None
        if self.preview_layer_id is not None:
            layer_id = self.preview_layer_id
            self.preview_layer_id = None
            QgsProject.instance().removeMapLayer(layer_id)
            configure_hmg_layer_tree()
        event.accept()

    def _show_score_preview(self, hazard, *_args):
        score = self.main.mesh_score_layer_combobox.currentLayer()
        field = getattr(constants, f"field_{hazard}")
        if score is None or field not in score.fields().names():
            QMessageBox.information(self.main, "点数プレビュー", "先にリスク値を計算してください。")
            return

        try:
            previous = QgsProject.instance().mapLayer(self.preview_layer_id or "")
            existing_view = previous is not None and self.preview_source_id == score.id()
            view = previous if existing_view else hmg_hazard_view(score, field)
            features, ranks, limit = self._rank_preview(view, field, hazard)
            if not features:
                QMessageBox.information(self.main, "点数プレビュー", "表示できるマスがありません。")
                return
            rank_field = f"t_{field}"
            self._write_rank_field(view, rank_field, features, ranks)
            style_hmg_rank_layer(view, rank_field, limit)

            title = getattr(self.main, f"label_classif_title_{hazard}").text()
            view.setCustomProperty("hmg/preview-label", f"{title}（プレビュー）")
            if not existing_view:
                add_to_map(view, "mesh_score_preview")
            self.preview_layer_id = view.id()
            self.preview_source_id = score.id()
            self.preview_hazard = hazard
            configure_hmg_layer_tree()
            tree = QgsProject.instance().layerTreeRoot()
            tree.findLayer(view.id()).setItemVisibilityChecked(True)
            tree.findLayer(score.id()).setItemVisibilityChecked(False)

            counts = Counter(ranks)
            points = list(range(limit + 1))
            if self.plot_widget is None:
                self.plot_widget = pg.plot(background="w")
                self.plot_widget.resize(500, 300)
                self.plot_widget.closeEvent = self._handle_plot_close
            else:
                self.plot_widget.clear()
            self.plot_widget.setWindowTitle(f"{title}の点数プレビュー")
            self.plot_widget.setTitle(f"{title}の点数分布（プレビュー）", color="#243343")
            self.plot_widget.setLabel("bottom", "点数")
            self.plot_widget.setLabel("left", "マス数")
            for axis in ("bottom", "left"):
                self.plot_widget.getAxis(axis).setPen("#52616f")
                self.plot_widget.getAxis(axis).setTextPen("#243343")
            self.plot_widget.getAxis("bottom").setTicks([[(point, str(point)) for point in points]])
            self.plot_widget.addItem(pg.BarGraphItem(
                x=points, height=[counts[point] for point in points], width=0.72,
                brushes=[pg.mkBrush("#94a3b8" if point == 0 else get_color_from_range(point, limit))
                         for point in points],
            ))
            self.plot_widget.setXRange(-0.6, limit + 0.6, padding=0)
            largest = max(counts.values())
            step = max(1, (largest + 4) // 5)
            self.plot_widget.getAxis("left").setTicks([[(n, str(n)) for n in range(0, largest + 1, step)]])
            self.plot_widget.setYRange(0, largest + step, padding=0)
        except (LayerScoringError, ValueError) as error:
            QMessageBox.warning(self.main, "点数プレビュー", str(error))

    def _rank_preview(self, layer, field, hazard):
        limit = getattr(self.main, f"classif_nbmax_{hazard}").value()
        stdev = getattr(self.main, f"radiobutton_stdev_{hazard}").isChecked()
        method = classify_standard_deviation_ranks if stdev else classify_tcg_ranks
        features = list(layer.getFeatures(QgsFeatureRequest().addOrderBy(field)))
        ranks = ranks_for_hazard(features, field, partial(method, max_rank=limit), max_rank=limit)
        return features, ranks, limit

    @staticmethod
    def _write_rank_field(layer, field, features, ranks):
        if layer.isEditable() or not layer.startEditing():
            raise LayerScoringError("点数を保存するには、対象レイヤーの編集を終了してください。")
        try:
            if layer.fields().indexFromName(field) < 0:
                if not layer.addAttribute(QgsField(field, QVariant.Int)):
                    raise LayerScoringError(f"点数フィールド「{field}」を追加できませんでした。")
                layer.updateFields()
            index = layer.fields().indexFromName(field)
            for feature, rank in zip(features, ranks):
                if not layer.changeAttributeValue(feature.id(), index, rank):
                    raise LayerScoringError(f"「{field}」の点数を更新できませんでした。")
            if not layer.commitChanges():
                raise LayerScoringError("点数を保存できませんでした: " + " / ".join(layer.commitErrors()))
        except Exception:
            if layer.isEditable():
                layer.rollBack()
            raise

    def _set_classified_hazard_score(self):
        """
        update hazard_score field 't_{hazard}' in target layer (default mesh_score)
        with score defined in UI (TCG方式, standard deviation or custom)
        """

        if not self.main.mesh_score_layer_combobox.currentLayer():
            error_message = "対象HMGデータレイヤ(例：mesh_score)が足りません。"
            QMessageBox.information(None, "エラー", error_message)
            return

        try:
            mesh_score_layer = self.main.mesh_score_layer_combobox.currentLayer()

            target = self.recalculation_target.currentData()
            game_mode = self.game_mode.isChecked()
            layer_fields = set(mesh_score_layer.fields().names())
            hazards = (
                list(self.active_hazards())
                if target == "all"
                else [target]
            )
            if target == "all" and not game_mode:
                hazards = [
                    hazard for hazard in hazards
                    if getattr(constants, f"field_{hazard}") in layer_fields
                ]
                if not hazards:
                    raise LayerScoringError("点数化に必要なリスク値がありません。")
            risk_fields = [
                getattr(constants, f"field_{hazard}") for hazard in hazards
            ]
            missing_risk_fields = [
                field for field in risk_fields if field not in layer_fields
            ]
            if missing_risk_fields:
                raise LayerScoringError(
                    "再計算に必要なリスク値フィールドがありません: "
                    + ", ".join(missing_risk_fields)
                )
            required_rank_fields = (
                [f"t_{getattr(constants, f'field_{hazard}')}" for hazard in constants.GAME_HAZARDS]
                if game_mode else self.main.pdf_exporter.selected_rank_fields()
            )
            available_ranks = layer_fields | {f"t_{field}" for field in risk_fields}
            missing_rank_fields = [field for field in required_rank_fields if field not in available_ranks]
            if missing_rank_fields:
                raise LayerScoringError(
                    "総合点に必要な災害の点数がありません。\n不足フィールド: "
                    + ", ".join(missing_rank_fields)
                )

            # list of added fields
            if "HZD" in layer_fields:
                mesh_score_layer.setCustomProperty(GAME_SCORES_STALE, True)
            rank_fields_added = self._calculate_ui_score(
                mesh_score_layer,
                self.main.custom_hmg_fieldname.text(),
                hazards,
            )

            game_result = None
            if game_mode:
                game_result = self._calculate_game_scores(mesh_score_layer)
            else:
                calculate_hazard_total(mesh_score_layer, required_rank_fields, discard_game_fields=True)
                style_hmg_score_layer(mesh_score_layer, constants.field_hazard_score)

            self._close_score_preview()
            # Use the same colors for stored scores and the preview.
            for hazard in hazards:
                field = getattr(constants, f"field_{hazard}")
                rank_field = f"t_{field}"
                if rank_field in rank_fields_added:
                    view = hmg_hazard_view(mesh_score_layer, field)
                    limit = getattr(self.main, f"classif_nbmax_{hazard}").value()
                    style_hmg_rank_layer(view, rank_field, limit)
                    add_to_map(view, f"mesh_score_{field}")
            ensure_hmg_basemaps()
            configure_hmg_layer_tree()

            # message end
            target_label = self.recalculation_target.currentText()
            output_tab = self.main.tabWidget.indexOf(self.main.tab_4_pdf)
            output_tab_name = self.main.tabWidget.tabText(output_tab)
            message = (
                f"点数化が完了しました（{target_label}）。\n"
                f"次は『{output_tab_name}』タブへ\n\n"
                "計算した属性:\n"
            )
            for rank_field in rank_fields_added:
                message += f"{rank_field}\n"
            if len(rank_fields_added) == 0:
                message += "なし"
            if game_result is not None:
                message += (
                    "\n\nゲーム用総合得点:"
                    f"\n- 総合得点倍率: {game_result.hzd_multiplier:.3f}"
                    f"\n- 総合得点の最大: {game_result.maximum_hzd}"
                )
                message += "\n\n" + format_score_summary(game_result.score_summary)
            QMessageBox.information(None, "完了", message)

        except Exception as e:
            QMessageBox.information(
                None,
                "エラー",
                f"エラーが発生しました：\n{e}",
            )
            return

    def _calculate_ui_score(
        self,
        mesh_score_layer: QgsVectorLayer,
        custom_field_name: str,
        hazards=None,
    ) -> list:
        added = []
        for hazard in self.active_hazards() if hazards is None else hazards:
            field = custom_field_name if hazard == "custom" else getattr(constants, f"field_{hazard}")
            if field not in mesh_score_layer.fields().names():
                continue
            features, ranks, _ = self._rank_preview(mesh_score_layer, field, hazard)
            rank_field = f"t_{field}"
            self._write_rank_field(mesh_score_layer, rank_field, features, ranks)
            added.append(rank_field)
        return added
