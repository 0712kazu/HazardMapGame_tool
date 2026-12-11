from qgis.PyQt.QtWidgets import QDialog, QMessageBox, QPushButton
from qgis.core import (
    QgsVectorLayer,
    QgsProject,
    QgsPrintLayout,
    QgsReadWriteContext,
    QgsLayoutExporter,
    QgsVectorFileWriter,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsMapLayerStyle,
)
from qgis.PyQt.QtXml import QDomDocument
from qgis.PyQt.QtGui import QPainter


from qgis.utils import iface

import os
import processing
import datetime
import constants

from converter.hmg2pdf import (
    label_pt_mesh,
    set_hmg01_ans_refuge,
    set_hmg02_base,
    set_hmg02_base_hillshade,
    set_hmg03_tile,
    set_hmg04_landuse,
    set_hmg05_elev,
    set_hmg06_slope,
    set_hmg07_earthquake,
    set_hmg08_tornado,
    set_hmg09_flood,
    set_hmg10_sediments,
    set_hmg11_tsunami,
    set_hmg12_landslip,
    set_hmg13_disaster,
    calculate_hazard_rank,
)
from hmg_utils import (
    HMG_FRAME_ID,
    add_xyz_basemap_layer,
    add_to_map,
    configure_hmg_layer_tree,
    style_hmg_score_layer,
    remove_layer,
)
from output.game_data_exporter import (
    OutputValidationError,
    export_game_data,
    export_processing_data,
)
from scoring.qgis_layer import GAME_SCORES_STALE, calculate_hazard_total, ordinary_scoring_layer


_HAZARD_PAGE_FIELDS = {
    "hmg06": constants.field_slope,
    "hmg07": constants.field_earthquake,
    "hmg08": constants.field_tornado,
    "hmg09": constants.field_kozui,
    "hmg10": constants.field_sediments,
    "hmg12": constants.field_jisuberi,
    "hmg13": constants.field_saigai,
}


class PDFExporter:
    def __init__(self, main: QDialog):
        self.plot_widget = None
        self.main = main
        self.canvas = iface.mapCanvas()

        self.main.pushButton_export_pdf.clicked.connect(self._on_export_pdf_clicked)
        self.main.pushButton_total_hazard.clicked.connect(self._on_total_hazard_clicked)
        self.main.pushButton_cancel_pdf.clicked.connect(lambda: self.main.close())
        self._add_data_export_button()
        self.main.pdf_output_target_layout.setColumnStretch(1, 1)
        layer_picker = self.main.mesh_score_layer_combobox
        layer_picker.layerChanged.connect(self._update_output_target)
        layer_picker.model().dataChanged.connect(self._update_output_target)
        self._update_output_target()

        # set default checkbox
        default_pdf_to_exports = [
            "hmg01",
            "hmg02",
            "hmg02b",
            "hmg03",
            "hmg04",
            "hmg05",
            "hmg06",
            "hmg09",
            "hmg10",
            "hmg11",
        ]
        for pdf_to_export in default_pdf_to_exports:
            checkbox = getattr(self.main, f"checkBox_{pdf_to_export}")
            checkbox.setChecked(True)

        # 竜巻は現在の処理・出力対象外
        self.main.checkBox_hmg08.setChecked(False)
        self.main.checkBox_hmg08.hide()
        self.main.label_hmg08.hide()

        # 地震は将来拡張用としてコードを残すが、現在の画面・出力対象にはしない
        self.main.checkBox_hmg07.setChecked(False)
        self.main.checkBox_hmg07.hide()
        self.main.label_hmg07.hide()

        for suffix in ("hmg12", "hmg13"):
            getattr(self.main, f"checkBox_{suffix}").setChecked(False)
            getattr(self.main, f"checkBox_{suffix}").hide()
            getattr(self.main, f"label_{suffix}").hide()

        self.main.radioButton_hmg11_tsunami.setChecked(True)
        self.main.radioButton_hmg11_tsunami.hide()
        self.main.radioButton_hmg11_surge.hide()
        self.main.radioButton_hmg11_tsunami.toggled.connect(self._update_coastal_page_name)

        # set default copyright
        self.main.pdf_map_copyright.setText(
            "©ハザードマップゲーム2022 ディレクティングマップ"
        )
        self.main.label_pdffolder.setText("出力先")
        self.main.label_maptitle.setText("出力名・PDFタイトル")

    def _update_coastal_page_name(self, tsunami):
        self.main.checkBox_hmg11.setText("津波" if tsunami else "高潮")

    def _find_layout_containing(self, layout, widget):
        for index in range(layout.count()):
            item = layout.itemAt(index)
            if item.widget() is widget:
                return layout
            child_layout = item.layout()
            if child_layout:
                found = self._find_layout_containing(child_layout, widget)
                if found:
                    return found
        return None

    def _add_data_export_button(self):
        button_layout = self._find_layout_containing(
            self.main.tab_4_pdf.layout(), self.main.pushButton_export_pdf
        )
        if button_layout is None:
            return
        self.export_data_button = QPushButton("処理データを出力", self.main)
        self.export_data_button.setObjectName("pushButton_export_game_data")
        self.export_data_button.clicked.connect(self._on_export_data_clicked)
        game_mode = self.main.hmg_data_classifier.game_mode
        game_mode.toggled.connect(self._update_output_mode)
        self._update_output_mode(game_mode.isChecked())
        button_layout.insertWidget(
            button_layout.indexOf(self.main.pushButton_export_pdf),
            self.export_data_button,
        )
        self.main.pushButton_export_pdf.setText("PDFを出力")

    def _selected_output_layer(self):
        layer = self.main.mesh_score_layer_combobox.currentLayer()
        return layer if layer is not None and layer.isValid() else None

    def _update_output_target(self, *_args):
        layer = self._selected_output_layer()
        self.main.label_pdf_target.setText(layer.name() if layer is not None else "未選択")

    def _update_output_mode(self, game_mode):
        self.main.label_pdf_mode.setText("守れ！サイガイ防衛隊" if game_mode else "通常版")
        self.main.pushButton_total_hazard.setText(
            "ゲーム用総合得点を表示" if game_mode else "総合点を再集計"
        )
        self.export_data_button.setText("処理データ・ゲームデータを出力" if game_mode else "処理データを出力")
        for button in (self.main.pushButton_total_hazard, self.export_data_button):
            button.setMinimumWidth(button.sizeHint().width())

    def _on_export_data_clicked(self):
        game_mode = self.main.hmg_data_classifier.game_mode.isChecked()
        layer = self._selected_output_layer()
        if layer is None:
            QMessageBox.information(
                None, "エラー", "点数を計算したメッシュレイヤを選択してください。"
            )
            return
        if game_mode and layer.customProperty(GAME_SCORES_STALE, False):
            QMessageBox.information(
                None, "エラー", "サイガイ防衛隊を選び、点数を再計算してから出力してください。"
            )
            return
        try:
            directory = self.main.pdf_folder.filePath()
            title = self.main.pdf_map_title.text()
            if game_mode:
                result = export_game_data(layer, directory, title)
                message = (
                    f"{result.feature_count}メッシュを出力しました。\n\n"
                    f"処理用:\n{result.processing_gpkg_path}\n\n"
                    f"サイガイ防衛隊用:\n{result.game_geojson_path}"
                )
            else:
                path = export_processing_data(layer, directory, title, self.selected_rank_fields())
                message = f"処理用GeoPackageを出力しました。\n{path}"
        except OutputValidationError as error:
            QMessageBox.information(None, "エラー", str(error))
            return

        QMessageBox.information(None, "完了", message)

    def _on_total_hazard_clicked(self):
        mesh_lyr = self._selected_output_layer()
        if mesh_lyr is None:
            error_message = "点数を計算したメッシュレイヤを選択してください。"
            QMessageBox.information(None, "エラー", error_message)
            return

        if self.main.hmg_data_classifier.game_mode.isChecked():
            if "HZD" not in mesh_lyr.fields().names() or mesh_lyr.customProperty(GAME_SCORES_STALE, False):
                QMessageBox.information(self.main, "ゲーム用総合得点を表示", "サイガイ防衛隊用の点数を計算／再計算してください。")
                return
            style_hmg_score_layer(mesh_lyr, "HZD")
            configure_hmg_layer_tree()
            return

        # check fields
        missing_fields = self._check_hazard_fields(mesh_lyr)
        if len(missing_fields) > 0:
            error_message = "エラーが発生しました。\n\n"
            error_message += "mesh_scoreレイヤに以下の属性が足りません。\n\n"
            error_message += "\n".join(missing_fields)
            QMessageBox.information(None, "エラー", error_message)
            return

        try:
            calculate_hazard_total(mesh_lyr, self.selected_rank_fields(), discard_game_fields=True)
            total_score_hazard = calculate_hazard_rank(mesh_lyr)
            style_hmg_score_layer(mesh_lyr, constants.field_hazard_score)

            # make mesh id and score label
            label_mesh_id = self._make_label_mesh_id(total_score_hazard)
            self._make_label_mesh_score(total_score_hazard, label_mesh_id)

            message = "点数の集計が完了しました。"
            message += "\n\n追加属性:"
            message += f"\n- {constants.field_hazard_score} (点数合計)"
            message += f"\n- {constants.field_hazard_rank} (点数合計のランク)"
            QMessageBox.information(None, "完了", message)

        except Exception as e:
            QMessageBox.information(
                None,
                "エラー",
                f"エラーが発生しました：\n{e}",
            )
            return

    def _on_export_pdf_clicked(self):
        # check parameters
        if not self.main.pdf_folder.filePath():
            error_message = "エラーが発生しました。\n\n"
            error_message += "出力先を指定してください。"
            QMessageBox.information(None, "エラー", error_message)
            return

        mesh_lyr = self._selected_output_layer()
        if mesh_lyr is None or mesh_lyr.extent().isEmpty():
            QMessageBox.information(self.main, "エラー", "点数を計算したメッシュレイヤを選択してください。")
            return

        # check fields
        missing_fields = self._check_hazard_fields(mesh_lyr)
        if len(missing_fields) > 0:
            error_message = "エラーが発生しました。\n\n"
            error_message += "mesh_scoreレイヤに以下の属性が足りません。\n\n"
            error_message += "\n".join(missing_fields)
            QMessageBox.information(None, "エラー", error_message)
            return

        # List of missing layers to message at the end of process
        missing_layers = []

        try:
            ranked_hazard = self._total_hazard_score(mesh_lyr)

            # Apply the PDF grid style only in the print layout.
            qml_file = os.path.join(
                os.path.dirname(__file__),
                constants.data_dir,
                "styles",
                "mesh_pdf_style.qml",
            )
            ranked_hazard.loadNamedStyle(qml_file)
            mesh_style = QgsMapLayerStyle()
            mesh_style.readFromLayer(ranked_hazard)
            mesh_style_xml = mesh_style.xmlData()

            def export_page(filename, hazard_name=""):
                self._export_pdf(filename, hazard_name, mesh_layer=mesh_lyr, mesh_style=mesh_style_xml)

            # export mesh as shapefile
            # set file prefix
            file_prefix = self.main.pdf_map_title.text()

            if self.main.pdf_map_title.text() == "":
                # set timestamp as prefix if no pdf title
                timestamp = datetime.datetime.now()
                file_prefix = timestamp.strftime("%Y%m%d%H%M%S")

            shp_file_name = f"{file_prefix}_HMG_hazard_score.shp"

            shp_path = os.path.join(
                self.main.pdf_folder.filePath(),
                shp_file_name,
            )
            QgsVectorFileWriter.writeAsVectorFormat(
                ranked_hazard,
                shp_path,
                "UTF-8",
                QgsCoordinateReferenceSystem("epsg:3857"),
                "ESRI Shapefile",
            )

            # create hazard score point layer from mesh centroid
            hazard_lyr = processing.run(
                "native:pointonsurface",
                {
                    "INPUT": ranked_hazard,
                    "ALL_PARTS": False,
                    "OUTPUT": "TEMPORARY_OUTPUT",
                },
            )["OUTPUT"]

            # remove layer if already exists
            remove_layer("hazard_score")
            add_to_map(hazard_lyr, "hazard_score")

            # make labels
            # label Mesh ID
            label_mesh_id = self._make_label_mesh_id(ranked_hazard)

            # label score
            label_mesh_score = self._make_label_mesh_score(ranked_hazard, label_mesh_id)

            # import basemaps

            # basemap: gsi standard
            # remove layer if already exists
            remove_layer("basemap_standard")
            gsi_std_lyr = add_xyz_basemap_layer(
                "https://cyberjapandata.gsi.go.jp/xyz/std/{z}/{x}/{y}.png",
                "basemap_standard",
            )

            # basemap: gsi coloured elevation
            remove_layer("basemap_relief")
            gsi_relief_lyr = add_xyz_basemap_layer(
                "https://cyberjapandata.gsi.go.jp/xyz/relief/{z}/{x}/{y}.png",
                "basemap_relief",
            )

            # basemap: gsi hillshade
            remove_layer("basemap_hillshade")
            gsi_hillshade_lyr = add_xyz_basemap_layer(
                "https://cyberjapandata.gsi.go.jp/xyz/hillshademap/{z}/{x}/{y}.png",
                "basemap_hillshade",
            )
            configure_hmg_layer_tree()

            # HMG01_ans : gsi standard only,
            # refuge score colors&count, total hazard score
            if self.main.checkBox_hmg01.isChecked():
                miss_lyrs = set_hmg01_ans_refuge(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(f"{file_prefix}_HMG01_ans.pdf")

            # HMG02_base : gsi standard
            if self.main.checkBox_hmg02.isChecked():
                set_hmg02_base(gsi_std_lyr)
                export_page(f"{file_prefix}_HMG02_base.pdf")

            # HMG02_base2: gsi standard and hillshade
            if self.main.checkBox_hmg02b.isChecked():
                set_hmg02_base_hillshade(gsi_std_lyr, gsi_hillshade_lyr)
                export_page(f"{file_prefix}_HMG02_base2.pdf")

            # HMG03_tile: gsi_standard, turn off mesh id label
            if self.main.checkBox_hmg03.isChecked():
                set_hmg03_tile(gsi_std_lyr)
                export_page(f"{file_prefix}_HMG03_tile.pdf")

            # HMG04_use: Landuse symbol gsi_standard 50%, redisplay mesh_id
            if self.main.checkBox_hmg04.isChecked():
                miss_lyrs = set_hmg04_landuse(gsi_std_lyr)
                missing_layers.extend(miss_lyrs)
                export_page(f"{file_prefix}_HMG04_use.pdf")

            # HMG05_elev: standard map with a colored elevation overlay
            if self.main.checkBox_hmg05.isChecked():
                set_hmg05_elev(gsi_std_lyr, gsi_relief_lyr)
                export_page(f"{file_prefix}_HMG05_elev.pdf")

            # HMG06_g04: slope symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg06.isChecked():
                miss_lyrs = set_hmg06_slope(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(f"{file_prefix}_HMG06_g04.pdf", constants.field_slope)

            # HMG07_b01: quake symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg07.isChecked():
                miss_lyrs = set_hmg07_earthquake(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(
                    f"{file_prefix}_HMG07_b01.pdf", constants.field_earthquake
                )

            # HMG08_a30 (OPTION): tornado symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg08.isChecked():
                miss_lyrs = set_hmg08_tornado(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(
                    f"{file_prefix}_HMG08_a30.pdf", constants.field_tornado
                )

            # HMG09_a31 : flood symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg09.isChecked():
                miss_lyrs = set_hmg09_flood(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(f"{file_prefix}_HMG09_a31.pdf", constants.field_kozui)

            # HMG10_a33 : sediment symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg10.isChecked():
                miss_lyrs = set_hmg10_sediments(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(
                    f"{file_prefix}_HMG10_a33.pdf", constants.field_sediments
                )

            # HMG11_a40 : tsunami OR surge symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg11.isChecked():
                if self.main.radioButton_hmg11_tsunami.isChecked():
                    hmg11_field = constants.field_tsunami
                elif self.main.radioButton_hmg11_surge.isChecked():
                    hmg11_field = constants.field_surge
                else:
                    error_message = "HMG11_a31の対象カラムが指定していません。\n"
                    error_message += "津波を指定します。"
                    QMessageBox.information(None, "エラー", error_message)

                miss_lyrs = set_hmg11_tsunami(
                    gsi_std_lyr, label_mesh_score, hmg11_field
                )
                missing_layers.extend(miss_lyrs)
                export_page(f"{file_prefix}_HMG11_a40.pdf", hmg11_field)

            # HMG12_a46 (OPTION): landslip symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg12.isChecked():
                miss_lyrs = set_hmg12_landslip(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(
                    f"{file_prefix}_HMG12_a46.pdf", constants.field_jisuberi
                )

            # HMG13_a48 (OPTION): disaster symbol & score, gsi_standard 50%
            if self.main.checkBox_hmg13.isChecked():
                miss_lyrs = set_hmg13_disaster(gsi_std_lyr, label_mesh_score)
                missing_layers.extend(miss_lyrs)
                export_page(f"{file_prefix}_HMG13_a48.pdf", constants.field_saigai)

            # Last make label score to hazard
            label_pt_mesh(label_mesh_score, f'"{constants.field_hazard_score}"', "red")

            # End process message
            message = "PDFの出力が完了しました。\n"
            if len(missing_layers) > 0:
                message += "\n以下のレイヤが足りないため、PDFに含まれません。\n"
                message += "\n".join(missing_layers)

            QMessageBox.information(None, "完了", message)

        except Exception as e:
            QMessageBox.information(
                None,
                "エラー",
                f"エラーが発生しました：\n{e}",
            )
            return

    def _pdf_frame(self, mesh_layer):
        project = QgsProject.instance()
        frames = project.mapLayersByName("waku")
        if mesh_layer is None:
            if len(frames) != 1:
                raise ValueError("盤面の枠を特定できません。")
            return frames[0].crs(), frames[0].extent()

        extent = mesh_layer.extent()
        frame_id = mesh_layer.customProperty(HMG_FRAME_ID, "")
        frame = project.mapLayer(frame_id) if frame_id else None
        if frame is None and mesh_layer.name() == "mesh_score" and len(frames) == 1:
            # Recognize older projects with a single conventional board and frame.
            if len(project.mapLayersByName("mesh_score")) == 1:
                frame = frames[0]
        if frame is not None and frame.isValid() and not frame.extent().isEmpty():
            transform = QgsCoordinateTransform(mesh_layer.crs(), frame.crs(), project)
            if frame.extent().contains(transform.transformBoundingBox(extent)):
                return frame.crs(), frame.extent()
        return mesh_layer.crs(), extent

    @staticmethod
    def _pdf_map_layers(project, mesh_layer):
        tree = project.layerTreeRoot()
        order = tree.customLayerOrder() if tree.hasCustomLayerOrder() else tree.layerOrder()
        layers = []
        for layer in order:
            if layer.id() == mesh_layer.id() or layer.name() == "mesh_score":
                if mesh_layer not in layers:
                    layers.append(mesh_layer)
            else:
                node = tree.findLayer(layer.id())
                if node is not None and node.isVisible():
                    layers.append(layer)
        if mesh_layer not in layers:
            layers.insert(0, mesh_layer)
        return layers

    def _export_pdf(self, pdf_file_name: str, hazard_name="", *, mesh_layer=None, mesh_style=None) -> None:
        """Export one page with the selected board's geometry and frame."""
        self._apply_background_style()
        project = QgsProject.instance()
        frame_crs, frame_extent = self._pdf_frame(mesh_layer)
        orientation = "landscape" if frame_extent.width() >= frame_extent.height() else "portrait"
        layout_template_path = os.path.join(
            os.path.dirname(__file__),
            constants.data_dir,
            "layouts",
            f"tcg_layout_a1_{orientation}.qpt",
        )

        with open(layout_template_path, "r") as f:
            xml_content = f.read()

        # Create a QDomDocument from the XML content
        doc = QDomDocument()
        doc.setContent(xml_content)
        composition = QgsPrintLayout(project)
        composition.loadFromTemplate(doc, QgsReadWriteContext())

        template_name = composition.name()
        manager = project.layoutManager()
        project.layoutManager().addLayout(composition)
        layout = manager.layoutByName(template_name)

        map_item = layout.itemById("tcg_map")
        map_item.setCrs(frame_crs)
        map_item.zoomToExtent(frame_extent)
        if mesh_layer is not None:
            map_item.setLayers(self._pdf_map_layers(project, mesh_layer))
            map_item.setKeepLayerSet(True)
            if mesh_style:
                map_item.setKeepLayerStyles(True)
                map_item.setLayerStyleOverrides({mesh_layer.id(): mesh_style})

        # retrieve text object and set text
        txt_title_item = layout.itemById("map_title")
        txt_title_item.setText(self.main.pdf_map_title.text())

        txt_year_item = layout.itemById("copyright")
        txt_year_item.setText(self.main.pdf_map_copyright.text())

        txt_year_item = layout.itemById("hazard_name")
        txt_year_item.setText(hazard_name)

        # Export PDF
        exporter = QgsLayoutExporter(layout)

        pdf_path = os.path.join(
            self.main.pdf_folder.filePath(),
            pdf_file_name,
        )
        if exporter.exportToPdf(pdf_path, QgsLayoutExporter.PdfExportSettings()) != QgsLayoutExporter.Success:
            raise OutputValidationError(f"PDFを保存できませんでした。\n{pdf_path}")

    def _apply_background_style(self):
        """QGIS画面とPDFで背景地図の濃さを一致させる。"""

        standard_layers = QgsProject.instance().mapLayersByName("basemap_standard")
        if standard_layers:
            standard_layers[0].setOpacity(1.0)

        hillshade_layers = QgsProject.instance().mapLayersByName("basemap_hillshade")
        if hillshade_layers:
            hillshade = hillshade_layers[0]
            hillshade.setOpacity(constants.HILLSHADE_OPACITY)
            try:
                multiply_mode = QPainter.CompositionMode.CompositionMode_Multiply
            except AttributeError:
                multiply_mode = QPainter.CompositionMode_Multiply
            hillshade.setBlendMode(multiply_mode)

    def _total_hazard_score(self, mesh_lyr: QgsVectorLayer) -> QgsVectorLayer:
        scored_hazard = ordinary_scoring_layer(mesh_lyr, self.selected_rank_fields())
        return calculate_hazard_rank(scored_hazard)

    def selected_rank_fields(self) -> list:
        fields = [
            f"t_{field}" for name, field in _HAZARD_PAGE_FIELDS.items()
            if getattr(self.main, f"checkBox_{name}").isChecked()
        ]
        if self.main.checkBox_hmg11.isChecked():
            if self.main.radioButton_hmg11_tsunami.isChecked():
                fields.append(f"t_{constants.field_tsunami}")
            elif self.main.radioButton_hmg11_surge.isChecked():
                fields.append(f"t_{constants.field_surge}")
        return fields

    def restore_rank_selection(self, rank_fields):
        for name, field in _HAZARD_PAGE_FIELDS.items():
            getattr(self.main, f"checkBox_{name}").setChecked(f"t_{field}" in rank_fields)
        tsunami = f"t_{constants.field_tsunami}" in rank_fields
        surge = f"t_{constants.field_surge}" in rank_fields
        self.main.checkBox_hmg11.setChecked(tsunami or surge)
        self.main.radioButton_hmg11_surge.setChecked(surge)
        self.main.radioButton_hmg11_tsunami.setChecked(not surge)

    def _check_hazard_fields(self, mesh_lyr: QgsVectorLayer) -> list:
        """Return hazard score fields which are missing"""
        mesh_lyr_fields = mesh_lyr.fields().names()
        return [field for field in self.selected_rank_fields() if field not in mesh_lyr_fields]

    def _make_label_mesh_id(self, mesh_lyr: QgsVectorLayer) -> QgsVectorLayer:
        label_mesh_id = processing.run(
            "native:pointonsurface",
            {
                "INPUT": mesh_lyr,
                "ALL_PARTS": False,
                "OUTPUT": "TEMPORARY_OUTPUT",
            },
        )["OUTPUT"]
        # remove layer if already exists
        remove_layer("label_id")
        add_to_map(label_mesh_id, "label_id")
        label_pt_mesh(label_mesh_id, '"id"', "#686868")
        label_mesh_id.setOpacity(0)

        return label_mesh_id

    def _make_label_mesh_score(
        self, mesh_lyr: QgsVectorLayer, mesh_centroid_lyr: QgsVectorLayer
    ) -> QgsVectorLayer:
        mesh_feature = next(mesh_lyr.getFeatures())
        mesh_edge_size = mesh_feature.geometry().length() / 4
        dy = mesh_edge_size / 5
        label_mesh_score = processing.run(
            "native:translategeometry",
            {
                "INPUT": mesh_centroid_lyr,
                "DELTA_X": 0,
                "DELTA_Y": -dy,
                "DELTA_Z": 0,
                "DELTA_M": 0,
                "OUTPUT": "TEMPORARY_OUTPUT",
            },
        )["OUTPUT"]
        # remove layer if already exists
        remove_layer("label_score")
        add_to_map(label_mesh_score, "label_score")
        label_pt_mesh(label_mesh_score, f'"{constants.field_hazard_score}"', "red")
        label_mesh_score.setOpacity(0)

        return label_mesh_score

    def _make_label_refuge(
        self, mesh_lyr: QgsVectorLayer, mesh_centroid_lyr: QgsVectorLayer
    ) -> QgsVectorLayer:
        mesh_feature = next(mesh_lyr.getFeatures())
        mesh_edge_size = mesh_feature.geometry().length() / 4
        dy = mesh_edge_size / 5
        label_hinan_count = processing.run(
            "native:translategeometry",
            {
                "INPUT": mesh_centroid_lyr,
                "DELTA_X": 0,
                "DELTA_Y": dy,
                "DELTA_Z": 0,
                "DELTA_M": 0,
                "OUTPUT": "TEMPORARY_OUTPUT",
            },
        )["OUTPUT"]
        # remove layer if already exists
        remove_layer(f"label_{constants.field_refuge}")
        add_to_map(label_hinan_count, f"label_{constants.field_refuge}")

        label_pt_mesh(label_hinan_count, f'"{constants.field_refuge}"', "#0070ff")
        label_hinan_count.setOpacity(0)

        return label_hinan_count
