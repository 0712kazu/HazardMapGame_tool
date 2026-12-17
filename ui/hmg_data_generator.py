import processing
import csv
from contextlib import contextmanager
from codecs import BOM_UTF8
from io import StringIO
import os
from pathlib import Path

from qgis.PyQt.QtWidgets import QDialog, QFileDialog, QMessageBox
from qgis.core import QgsProject, QgsRectangle, QgsPointXY
from qgis.PyQt import QtCore
from qgis.utils import iface

import constants

from hmg_utils import (
    HMG_FRAME_ID,
    add_to_map, configure_hmg_layer_tree, ensure_hmg_basemaps,
    hmg_hazard_view, is_hmg_layer, remove_layer, style_hmg_score_layer,
)
from converter.processing_data import ProcessingData, readonly
from converter.seamless2hmg import (
    seamless2hmg_kosui,
    seamless2hmg_custom,
    seamless2hmg_jisuberi,
    seamless2hmg_saigai,
    seamless2hmg_sediments,
    seamless2hmg_tsunami,
    seamless2hmg_surge,
    seamless2hmg_tokyo_surge,
    tokyo_bay_intersects,
    seamless2hmg_earthquake,
    seamless2hmg_slope,
    seamless2hmg_landuse,
)
from converter.mesh_maker import (
    generate_mesh_city,
    generate_mesh_point,
    exclude_offshore_mesh,
    set_mesh_id,
)

from hmg_utils import set_map_canvas_to_webmercator
from maptool import POIMapTool


class HMGDataGenerator:
    def __init__(self, main: QDialog):
        self.main = main
        self.canvas = iface.mapCanvas()

        # set map to webmercator
        set_map_canvas_to_webmercator()

        # ラムダ式でもconnectできる
        self.main.pushButton_choosepnt.clicked.connect(self.activate_maptool_point)
        self.main.pushButton_mesh.clicked.connect(self.generate_mesh)
        self.main.pushButton_cancel_2.clicked.connect(lambda: self.main.close())
        self.main.pushButton_processhmg.clicked.connect(self.process_hmg)

        # 都道府県リストを読み込む
        self.main.comboBox_pref.currentTextChanged.connect(self._on_pref_changed)

        self._set_shikuchoson_csv_data()
        self.main.cache_folder.fileChanged.connect(
            self._set_shikuchoson_csv_data
        )

        with open(self.pref_city_csv, "r") as f:
            reader = csv.DictReader(f)
            knames = list(dict.fromkeys([row["KNAME"] for row in reader]))
            for kname in knames:
                self.main.comboBox_pref.addItem(kname)

        self.main.comboBox_city.currentTextChanged.connect(self._on_city_changed)

        # Filter pref cities by text
        self.main.filter_pref.textChanged.connect(self._on_pref_filter_changed)
        self.main.filter_city.textChanged.connect(self._on_city_filter_changed)

        # initialize a1 scale
        self._on_city_changed()
        self.main.a1_scale_widget.setScale(25000)

        # set log file
        self._set_log_csv_data()
        self.main.FileWidget_log.fileChanged.connect(self._set_log_csv_data)
        self.main.comboBox_meshprodlog.currentIndexChanged.connect(self._on_log_changed)
        self.main.pushButton_savelog.clicked.connect(self.save_log)
        self.main.pushButton_deletelog.clicked.connect(self.delete_log)
        self.main.pushButton_exportlog.clicked.connect(self.export_logs)

        # mesh size
        self.main.nb_mesh1.setRange(1, 12)
        self.main.nb_mesh1.setValue(12)
        self.main.nb_mesh2.setRange(1, 8)
        self.main.nb_mesh2.setValue(8)
        self.main.radioButton_point.toggled.connect(self._set_mesh_method_controls)
        self.main.pushButton_mesh_game_preset.clicked.connect(self._set_game_mesh_size)
        self._set_mesh_method_controls(self.main.radioButton_point.isChecked())

        # default inland value
        self.main.spin_inland_percentage.setValue(10)

    def _set_mesh_method_controls(self, use_point):
        self.main.mesh_city_inputs.setEnabled(not use_point)
        self.main.mesh_point_inputs.setEnabled(use_point)

    def _set_game_mesh_size(self):
        self.main.nb_mesh1.setValue(7)
        self.main.nb_mesh2.setValue(7)

    def _set_log_csv_data(self):
        # Take csv file in data folder as default, and CSV log data if provided
        if self.main.FileWidget_log.filePath():
            self.log_csv = self.main.FileWidget_log.filePath()
        else:
            self.log_csv = os.path.join(
                os.path.dirname(__file__), constants.data_dir, "mesh_production_log.csv"
            )

        try:
            _, _, logs = self._read_log_csv(Path(self.log_csv).read_bytes())
        except (OSError, ValueError, csv.Error) as error:
            self._refresh_log_list([], available=False)
            QMessageBox.warning(self.main, "ログCSVを開けません", str(error))
            return
        self._refresh_log_list(logs)

    def _refresh_log_list(self, logs, *, available=True):
        combo = self.main.comboBox_meshprodlog
        with QtCore.QSignalBlocker(combo):
            combo.clear()
            combo.addItem("選択してください")
            combo.addItems(list(dict.fromkeys(row["title"] for row in logs)))
        self.main.pushButton_deletelog.setEnabled(False)
        self.main.pushButton_savelog.setEnabled(available)
        self.main.pushButton_exportlog.setEnabled(available)

    @staticmethod
    def _read_log_csv(payload):
        encoding = "utf-8-sig" if payload.startswith(BOM_UTF8) else "utf-8"
        try:
            contents = payload.decode(encoding)
        except UnicodeDecodeError:
            if encoding == "utf-8-sig":
                raise
            encoding = "cp932"
            contents = payload.decode(encoding)
        reader = csv.DictReader(StringIO(contents, newline=""))
        fields = reader.fieldnames
        if not fields or "title" not in fields:
            raise ValueError("ログCSVに title 列がありません。")
        logs = list(reader)
        if any(None in row or any(value is None for value in row.values()) for row in logs):
            raise ValueError("ログCSVに見出しと列数が一致しない行があります。")
        return encoding, fields, logs

    @staticmethod
    def _write_log_file(path, payload):
        output = QtCore.QSaveFile(str(path))
        if not output.open(QtCore.QIODevice.WriteOnly):
            raise OSError(output.errorString())
        if output.write(payload) != len(payload):
            error = output.errorString()
            output.cancelWriting()
            raise OSError(error)
        if not output.commit():
            raise OSError(output.errorString())

    @contextmanager
    def _edit_log_csv(self):
        lock = QtCore.QLockFile(str(Path(self.log_csv).resolve()) + ".lock")
        if not lock.tryLock():
            raise OSError("ログCSVを編集中か、保存先に書き込めません。")
        try:
            yield
        finally:
            lock.unlock()

    def _write_log_csv(self, encoding, fields, logs):
        output = StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows(logs)
        self._write_log_file(Path(self.log_csv).resolve(), output.getvalue().encode(encoding))

    def _on_log_changed(self, index):
        self.main.pushButton_deletelog.setEnabled(index > 0)
        if index <= 0:
            return

        # set map to webmercator
        set_map_canvas_to_webmercator()

        try:
            _, _, rows = self._read_log_csv(Path(self.log_csv).read_bytes())
        except (OSError, ValueError, csv.Error) as error:
            QMessageBox.warning(self.main, "ログCSVを開けません", str(error))
            return
        logs = [
            row for row in rows
            if row["title"] == self.main.comboBox_meshprodlog.currentText()
        ]
        for log in logs:
            if log["type"] == "city":
                self.main.filter_pref.setText("")
                self.main.filter_city.setText("")
                self.main.radioButton_city.setChecked(True)
                self.main.comboBox_pref.setCurrentText(log["pref"])
                self.main.comboBox_city.setCurrentText(log["city"])
                self._on_city_changed()
            if log["type"] == "point":
                self.main.radioButton_point.setChecked(True)
                self.main.comboBox_orientation.setCurrentText(log["orientation"])
                self.main.lineEdit_x.setText(log["center_x"])
                self.main.lineEdit_y.setText(log["center_y"])
                self.main.nb_mesh1.setValue(int(log["mesh_size_long"]))
                self.main.nb_mesh2.setValue(int(log["mesh_size_short"]))
                self.main.a1_scale_widget.setScale(float(log["scale"].split(":")[1]))
                iface.mapCanvas().zoomScale(120000)
                iface.mapCanvas().setCenter(
                    QgsPointXY(float(log["center_x"]), float(log["center_y"]))
                )

    def save_log(self):
        # checkpoint 1: title should not be empty
        if self.main.lineEdit_title.text() == "":
            QMessageBox.information(None, "エラー", "ログ名を指定してください。")
            return

        if self.main.radioButton_city.isChecked():
            log = {
                "title": self.main.lineEdit_title.text(),
                "paper_size": "A1",
                "type": "city",
                "pref": self.main.comboBox_pref.currentText(),
                "city": self.main.comboBox_city.currentText(),
                "scale": self.main.a1_scale_label.text(),
                "orientation": "",
                "center_x": "",
                "center_y": "",
                "mesh_size_long": 12,
                "mesh_size_short": 8,
            }

        if self.main.radioButton_point.isChecked():
            # checkpoint 3 : center point should be set
            if self.main.lineEdit_x.text() == "" or self.main.lineEdit_y.text() == "":
                QMessageBox.information(
                    None,
                    "エラー",
                    "中心点を指定してください。",
                )
                return
            log = {
                "title": self.main.lineEdit_title.text(),
                "paper_size": "A1",
                "type": "point",
                "pref": "",
                "city": "",
                "scale": f"1:{round(self.main.a1_scale_widget.scale())}",
                "orientation": self.main.comboBox_orientation.currentText(),
                "center_x": self.main.lineEdit_x.text(),
                "center_y": self.main.lineEdit_y.text(),
                "mesh_size_long": self.main.nb_mesh1.value(),
                "mesh_size_short": self.main.nb_mesh2.value(),
            }
        try:
            with self._edit_log_csv():
                encoding, fields, logs = self._read_log_csv(Path(self.log_csv).read_bytes())
                if any(row["title"] == log["title"] for row in logs):
                    raise ValueError(f"ログ名「{log['title']}」は既に使用されています。")
                logs.append(log)
                self._write_log_csv(encoding, fields, logs)
        except (OSError, ValueError, csv.Error) as error:
            QMessageBox.warning(self.main, "履歴を保存できません", str(error))
            return
        self._refresh_log_list(logs)

        QMessageBox.information(
            None,
            "Information",
            f"ログ「{self.main.lineEdit_title.text()}」を保存しました。",
        )

    def delete_log(self):
        combo = self.main.comboBox_meshprodlog
        if combo.currentIndex() <= 0:
            return
        title = combo.currentText()
        answer = QMessageBox.question(
            self.main, "履歴の削除", f"ログ「{title}」を削除しますか？",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            with self._edit_log_csv():
                encoding, fields, logs = self._read_log_csv(Path(self.log_csv).read_bytes())
                remaining = [row for row in logs if row["title"] != title]
                if len(logs) - len(remaining) > 1:
                    raise ValueError(f"同じログ名「{title}」が複数あります。CSVでログ名を確認してください。")
                if remaining != logs:
                    self._write_log_csv(encoding, fields, remaining)
        except (OSError, ValueError, csv.Error) as error:
            QMessageBox.warning(self.main, "履歴を削除できません", str(error))
            return
        self._refresh_log_list(remaining)

    def export_logs(self):
        source = Path(self.log_csv)
        filename, _ = QFileDialog.getSaveFileName(
            self.main, "ログCSVを保存", source.name, "CSV (*.csv)",
        )
        if not filename:
            return
        if not filename.lower().endswith(".csv"):
            filename += ".csv"
        target = Path(filename)
        try:
            if target.resolve() == source.resolve():
                return
            self._write_log_file(target, source.read_bytes())
        except OSError as error:
            QMessageBox.warning(self.main, "ログCSVを保存できません", str(error))

    def _set_shikuchoson_csv_data(self):
        # An incomplete path may be emitted while the user edits the folder.
        try:
            self.pref_city_csv = ProcessingData(self.main.cache_folder.filePath()).copied("city")
        except (OSError, ValueError, KeyError):
            self.pref_city_csv = None
        if not self.pref_city_csv:
            self.pref_city_csv = os.path.join(
                os.path.dirname(__file__), constants.data_dir, constants.SEAMLESS_FILE_CITIES
            )

        # re-initialize pref-city list
        self.main.comboBox_pref.clear()
        self.main.filter_pref.clear()
        self.main.filter_city.clear()
        # add default value
        self.main.comboBox_pref.addItem("都道府県名")
        with open(self.pref_city_csv, "r") as f:
            reader = csv.DictReader(f)
            knames = list(dict.fromkeys([row["KNAME"] for row in reader]))
            for kname in knames:
                self.main.comboBox_pref.addItem(kname)

    def _on_pref_filter_changed(self):
        text = self.main.filter_pref.text()
        self.main.comboBox_pref.clear()
        # add default value
        self.main.comboBox_city.addItem("都道府県名")

        with open(self.pref_city_csv, "r") as f:
            reader = csv.DictReader(f)
            names = list(
                dict.fromkeys(
                    [
                        row["KNAME"]
                        for row in reader
                        if row["KNAME"].startswith(text)
                        or row["KKANA"].startswith(text)
                    ]
                )
            )
            for name in names:
                self.main.comboBox_pref.addItem(name)
        self.main.filter_city.clear()
        # add default value
        self.main.comboBox_city.addItem("市区町村名")

    def _on_city_filter_changed(self):
        text = self.main.filter_city.text()
        self.main.comboBox_city.clear()
        # add default value
        self.main.comboBox_city.addItem("市区町村名")

        with open(self.pref_city_csv, "r") as f:
            reader = csv.DictReader(f)
            names = list(
                dict.fromkeys(
                    [
                        row["NAME"]
                        for row in reader
                        if row["KNAME"] == self.main.comboBox_pref.currentText()
                        if row["NAME"].startswith(text) or row["KANA"].startswith(text)
                    ]
                )
            )
            for name in names:
                self.main.comboBox_city.addItem(name)

    def _on_pref_changed(self, text):
        self.main.comboBox_city.clear()
        # add default value
        self.main.comboBox_city.addItem("市区町村名")
        with open(self.pref_city_csv, "r") as f:
            reader = csv.DictReader(f)
            names = list(
                dict.fromkeys([row["NAME"] for row in reader if row["KNAME"] == text])
            )
            for name in names:
                self.main.comboBox_city.addItem(name)

    def _on_city_changed(self):
        try:
            # get city bbox
            with open(self.pref_city_csv, "r") as f:
                reader = csv.DictReader(f)
                bbox = [
                    [row["x_min"], row["x_max"], row["y_min"], row["y_max"]]
                    for row in reader
                    if row["KNAME"] == self.main.comboBox_pref.currentText()
                    and row["NAME"] == self.main.comboBox_city.currentText()
                ][0]

            # set map canvas to city extent
            self.canvas.setExtent(
                QgsRectangle(
                    float(bbox[0]), float(bbox[2]), float(bbox[1]), float(bbox[3])
                )
            )
            self.canvas.refresh()

            # calculate A1 scale
            scale = self._get_a1_scale_from_city_bbox(bbox)

            # スケールの閾値
            scale_threshold = 25000

            display_scale = f"1:{round(scale)}"
            if scale < scale_threshold:
                # 縮尺分母が25000以下の場合（例：22000）,強制的に25000にする
                display_scale = f"1:{round(scale)} → 1:25000"

            self.main.a1_scale_label.setText(display_scale)

        except IndexError:
            pass

    def _get_a1_scale_from_city_bbox(self, bbox: list) -> float:
        space = 200  # 余白
        mesh_size = 0.06  # メッシュのサイズin A1 paper=6cm

        # メッシュ数
        long_size_n = 12

        grid_x_min = float(bbox[0]) - space
        grid_x_max = float(bbox[1]) + space
        grid_y_min = float(bbox[2]) - space
        grid_y_max = float(bbox[3]) + space

        size_x = grid_x_max - grid_x_min
        size_y = grid_y_max - grid_y_min

        long_side = max([size_x, size_y])

        scale = long_side / (mesh_size * long_size_n)

        return scale

    def activate_maptool_point(self):
        # set map to webmercator
        set_map_canvas_to_webmercator()

        self.main.setWindowFlags(QtCore.Qt.WindowStaysOnTopHint)

        def show_xy(point):
            self.main.lineEdit_x.setText(str(point.x()))
            self.main.lineEdit_y.setText(str(point.y()))
            self.main.setWindowFlag(QtCore.Qt.WindowStaysOnTopHint, False)
            self.main.show()

        maptool = POIMapTool()
        maptool.clicked.connect(show_xy)
        iface.mapCanvas().setMapTool(maptool)

    def generate_mesh(self):
        # set map to webmercator
        set_map_canvas_to_webmercator()
        try:
            directory = self.main.cache_folder.filePath()
            data = ProcessingData(directory) if directory else None
            if data and self.main.radioButton_city.isChecked():
                data.copied("city")  # A missing published CSV is not the built-in list.
            if self.main.radioButton_city.isChecked():
                # 市区町村からメッシュを作成する

                # check selected pref city
                if self.main.comboBox_pref.currentText() == "都道府県名":
                    QMessageBox.information(
                        None,
                        "エラー",
                        "都道府県を指定してください。",
                    )
                    return
                if self.main.comboBox_city.currentText() == "市区町村名":
                    QMessageBox.information(
                        None,
                        "エラー",
                        "市区町村を指定してください。",
                    )
                    return

                mesh_lyr = generate_mesh_city(
                    self.main.comboBox_pref.currentText(),
                    self.main.comboBox_city.currentText(),
                    self.pref_city_csv,
                )

            elif self.main.radioButton_point.isChecked():
                if (
                    self.main.lineEdit_x.text() == ""
                    or self.main.lineEdit_y.text() == ""
                ):
                    QMessageBox.information(
                        None,
                        "エラー",
                        "中心点を指定してください。",
                    )
                    return
                # 中心点座標からメッシュを作成する
                mesh_lyr = generate_mesh_point(
                    float(self.main.lineEdit_x.text()),
                    float(self.main.lineEdit_y.text()),
                    self.main.nb_mesh1.value(),
                    self.main.nb_mesh2.value(),
                    self.main.comboBox_orientation.currentText(),
                    self.main.a1_scale_widget.scale(),
                )

            # exclude offshore mesh (more than 90% of water)
            if data and "l03" in data.layers:
                land_mask = data.polygons("l03", mesh_lyr.extent(), mask=True)
                mesh_lyr = exclude_offshore_mesh(
                    mesh_lyr, None, self.main.spin_inland_percentage.value(), land_mask=land_mask,
                )
            else:
                message = "処理用データに土地利用がありません。\n"
                message += "マスに陸域率を100%に指定します。"
                QMessageBox.information(None, "お知らせ", message)
                mesh_lyr = processing.run(
                    "native:fieldcalculator",
                    {
                        "INPUT": mesh_lyr,
                        "FIELD_NAME": "land_rate",
                        "FIELD_TYPE": 0,
                        "FIELD_LENGTH": 0,
                        "FIELD_PRECISION": 0,
                        "FORMULA": "1",
                        "OUTPUT": "TEMPORARY_OUTPUT",
                    },
                )["OUTPUT"]

            # set mesh_id with left to right then up to bottom order
            set_mesh_id(mesh_lyr)

            add_to_map(mesh_lyr, "mesh")

            score_tab = self.main.tabWidget.indexOf(self.main.tab_3_hmg_data_generator)
            tab_name = self.main.tabWidget.tabText(score_tab)
            risk_button = self.main.pushButton_processhmg.text()
            QMessageBox.information(
                self.main,
                "メッシュ作成完了",
                f"メッシュを作成しました。\n\n次は「{tab_name}」タブで「{risk_button}」を押してください。",
            )

        except Exception as e:
            QMessageBox.information(
                None,
                "エラー",
                f"エラーが発生しました：\n{e}",
            )
            return

    def process_hmg(self):
        # error handling
        if not QgsProject.instance().mapLayersByName("waku"):
            error_message = "エラーが発生しました。\n\n"
            error_message += "「waku」レイヤがありません。"
            QMessageBox.information(None, "エラー", error_message)
            return

        if not QgsProject.instance().mapLayersByName("mesh"):
            error_message = "エラーが発生しました。\n\n"
            error_message += "「mesh」レイヤがありません。"
            QMessageBox.information(None, "エラー", error_message)
            return

        # list of hazard processed
        hmg_processed = []

        try:
            active = self.main.hmg_data_classifier.active_hazards()
            data = ProcessingData(self.main.cache_folder.filePath())
            directory = data.root
            project = QgsProject.instance()
            waku_lyr = project.mapLayersByName("waku")[0]
            mesh_lyr = project.mapLayersByName("mesh")[0]
            previous_risk = [
                layer.id() for layer in project.mapLayers().values()
                if layer.name().startswith("seamless_") and is_hmg_layer(layer)
            ]

            bounds = waku_lyr.extent()
            remove_layer("seamless_landuse")
            if "l03" in data.layers:
                landuse = data.polygons("l03", bounds)
                if landuse.featureCount():
                    seamless2hmg_landuse(landuse, waku_lyr)

            if "a31" in data.layers:
                mesh_lyr = seamless2hmg_kosui(data, waku_lyr, mesh_lyr, iface)
                hmg_processed.append(constants.field_kozui)

            remove_layer("seamless_sediment")
            if "a33" in data.layers:
                mesh_lyr = seamless2hmg_sediments(data, mesh_lyr, waku_lyr)
                hmg_processed.append(constants.field_sediments)

            bay = tokyo_bay_intersects(waku_lyr)
            surge_lyr = None
            if "a49" in data.layers and (bay or "surge" in active):
                surge_lyr = data.polygons("a49", bounds)
            supplement = bay and surge_lyr is not None and any(
                str(f["A49_002"]).strip() == "13" for f in surge_lyr.getFeatures()
            )
            if supplement:
                mesh_lyr = seamless2hmg_tokyo_surge(data, mesh_lyr, waku_lyr, iface)
            else:
                remove_layer("seamless_tokyo_surge")

            if "a40" in data.layers or supplement:
                mesh_lyr = seamless2hmg_tsunami(data, mesh_lyr, waku_lyr, iface, use_tokyo_surge=bay)
                hmg_processed.append(constants.field_tsunami)

            for key, hazard, calculate in (
                ("a46", "jisuberi", seamless2hmg_jisuberi),
                ("a48", "saigai", seamless2hmg_saigai),
            ):
                if hazard in active and key in data.layers:
                    layer = readonly(data.copied(key), hazard)
                    if not layer.isValid():
                        raise ValueError(f"{key} の処理用データを開けません。")
                    mesh_lyr = calculate(layer, mesh_lyr, waku_lyr)
                    hmg_processed.append(getattr(constants, "field_" + hazard))

            if "surge" in active and surge_lyr is not None:
                mesh_lyr = seamless2hmg_surge(surge_lyr, mesh_lyr, waku_lyr)
                hmg_processed.append(constants.field_surge)

            for key, hazard, calculate in (
                ("b01", "earthquake", seamless2hmg_earthquake),
                ("g04", "slope", seamless2hmg_slope),
            ):
                if hazard in active and key in data.layers:
                    mesh_lyr = calculate(data.polygons(key, bounds), mesh_lyr, waku_lyr)
                    hmg_processed.append(getattr(constants, "field_" + hazard))

            if "custom" in active:
                name = self.main.custom_hmg_seamlessfilename.text().strip()
                if not name or Path(name).name != name:
                    raise ValueError("追加災害のシームレスファイル名を入力してください。")
                path = directory / (name if name.lower().endswith(".gpkg") else name + ".gpkg")
                if path.is_file():
                    layer = readonly(path, "hazard_custom_merged")
                    if not layer.isValid():
                        raise ValueError(f"追加災害を開けません: {path.name}")
                    methods = {
                        "sumsurf": "sum_surfaces", "sumsurfvalue": "sum_surfaces_values",
                        "centroidmean": "centroid_value_mean", "countpoints": "count_points",
                    }
                    method = next(value for key, value in methods.items()
                                  if getattr(self.main, f"btn_custom_calc_{key}").isChecked())
                    mesh_lyr = seamless2hmg_custom(
                        layer, mesh_lyr, waku_lyr, constants.field_custom, method,
                        self.main.custom_seamless_fieldname.text().strip(),
                        self.main.custom_inland_adjust_checkbox.isChecked(),
                    )
                    if constants.field_custom not in mesh_lyr.fields().names():
                        return
                    hmg_processed.append(constants.field_custom)

            # if no seamless data , message it
            if len(hmg_processed) == 0:
                message = "対象の処理用データがありません。"
                QMessageBox.information(None, "完了", message)
                return

            # Honor the classification settings already selected in the score tab.
            self.main.hmg_data_classifier._calculate_ui_score(
                mesh_lyr, self.main.custom_hmg_fieldname.text(),
            )

            # Replace the previous board's display copies.
            project.removeMapLayers(previous_risk + [
                layer.id() for layer in project.mapLayers().values()
                if layer.name() == "mesh_score"
                or (layer.name().startswith("mesh_score_") and is_hmg_layer(layer))
            ])
            for hazard in hmg_processed:
                hazard_lyr = hmg_hazard_view(mesh_lyr, hazard)
                add_to_map(hazard_lyr, f"mesh_score_{hazard}")

            # Add final mesh score (all) layer to map
            mesh_lyr.setCustomProperty(HMG_FRAME_ID, waku_lyr.id())
            add_to_map(mesh_lyr, "mesh_score")
            style_hmg_score_layer(mesh_lyr, None)
            style_hmg_score_layer(waku_lyr, None, board=True)

            # set for HMG classifier
            self.main.mesh_score_layer_combobox.setLayer(mesh_lyr)

            ensure_hmg_basemaps()
            configure_hmg_layer_tree()

            score_button = self.main.pushButton_classify.text()
            QMessageBox.information(
                self.main,
                "リスク値の計算完了",
                f"リスク値を計算しました。\n\n次は「{score_button}」を押してください。",
            )

        except Exception as e:
            QMessageBox.information(
                None,
                "エラー",
                f"エラーが発生しました：\n{e}",
            )
            return
