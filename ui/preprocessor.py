import glob
import os
import sqlite3
import shutil
import subprocess
import csv

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import QDialog, QFileDialog, QMessageBox, QProgressDialog, QPushButton
from qgis.core import QgsVectorLayer

from constants import (
    INPUT_DIR_KOZUI,
    INPUT_DIR_SEDIMENTS,
    INPUT_DIR_TSUNAMI,
    INPUT_DIR_JISUBERI,
    INPUT_DIR_SAIGAI,
    INPUT_DIR_SURGE,
    INPUT_DIR_EARTHQUAKE,
    INPUT_DIR_SLOPE,
    INPUT_DIR_TOCHIRIYOU,
    INPUT_DIR_SHIKUCHOSON,
    SEAMLESS_FILE_FLOOD,
    SEAMLESS_FILE_LANDSLIP,
    SEAMLESS_FILE_SEDIMENTS,
    SEAMLESS_FILE_TSUNAMI,
    SEAMLESS_FILE_DISASTER,
    SEAMLESS_FILE_SURGE,
    SEAMLESS_FILE_EARTHQUAKE,
    SEAMLESS_FILE_SLOPE,
    SEAMLESS_FILE_CITIES,
    SEAMLESS_FILE_LANDUSE_2021,
    OUTPUT_DIR,
    field_kozui,
    field_tsunami,
    field_tokyo_surge,
)
from converter.cache_location import check_cache_folder
from converter.flood_import import import_flood_files
from converter.landuse import LanduseTiles, import_landuse_2021
from converter.seamless_import import import_vectors
from converter.seamless2hmg import prepare_imported_inundation_tiles
from converter.sediment_tiles import SedimentTiles, import_sediment_files
from converter.tsunami_import import import_surge_files, import_tsunami_files
from ui.import_history import review_import_sources, show_import_history
from hmg_utils import (
    get_shapefiles_from_dir,
    unpack_zips_from_dir,
    geom_type_from_shp,
    merge_shapefiles,
)


class Preprocessor:
    def __init__(self, main: QDialog):
        self.main = main
        self.main.setWindowFlags(
            Qt.WindowMinimizeButtonHint
            | Qt.WindowCloseButtonHint
            | Qt.WindowMaximizeButtonHint
        )

        self.main.pushButton_run_2.clicked.connect(self.run)
        history_button = QPushButton("取り込み履歴", self.main)
        history_button.setObjectName("pushButton_import_history")
        history_button.clicked.connect(self._show_import_history)
        self.main.horizontalLayout_2.insertWidget(1, history_button)
        self.main.pushButton_cancel.clicked.connect(self.main.close)

        self.main.pushButton_select_dir.clicked.connect(
            self.load_elements_files_from_dir
        )

        # custom hazards
        self.main.custom_seamless_filename.textChanged.connect(
            self._on_custom_seamless_name_changed
        )
        self.main.radioButton_custom_type_csv.clicked.connect(
            self._on_custom_csv_clicked
        )
        self.main.radioButton_custom_geom_polygon.clicked.connect(
            self._on_custom_polygon_clicked
        )
        # Default option to Shapefile and Polygon
        # Custom method Sum surfaces as Default
        self.main.radioButton_custom_type_shp.setChecked(True)
        self.main.radioButton_custom_geom_polygon.setChecked(True)

        self.seamless_processed = []

    def load_elements_files_from_dir(self):
        """
        指定されたフォルダから複数のファイルを探し見つけたらFileWidgetに反映する
        """
        selected_dir = QFileDialog.getExistingDirectory(self.main, "フォルダを選択")

        for folder_name, filewidget in (
            (INPUT_DIR_KOZUI, self.main.QgsFileWidget_kozui),
            (INPUT_DIR_SEDIMENTS, self.main.QgsFileWidget_sediments),
            (INPUT_DIR_TSUNAMI, self.main.QgsFileWidget_tsunami),
            (INPUT_DIR_JISUBERI, self.main.QgsFileWidget_jisuberi),
            (INPUT_DIR_SAIGAI, self.main.QgsFileWidget_saigai),
            (INPUT_DIR_SURGE, self.main.QgsFileWidget_surge),
            (INPUT_DIR_EARTHQUAKE, self.main.QgsFileWidget_earthquake),
            (INPUT_DIR_SLOPE, self.main.QgsFileWidget_slope),
            (INPUT_DIR_TOCHIRIYOU, self.main.QgsFileWidget_tochiriyou),
            (INPUT_DIR_SHIKUCHOSON, self.main.QgsFileWidget_shikuchoson),
            (OUTPUT_DIR, self.main.FileWidgetSeamlessDir),
        ):
            folders = glob.glob(
                os.path.join(selected_dir, folder_name), recursive=False
            )

            # ファイルが見つかったならウィジェットに反映する
            if len(folders) > 0:
                filewidget.setFilePath(folders[0])

    def _on_custom_seamless_name_changed(self):
        # set same named on HMG generator text box
        self.main.custom_hmg_seamlessfilename.setText(
            self.main.custom_seamless_filename.text()
        )

    def _on_custom_csv_clicked(self):
        # when CSV, force geometry format to be polygon
        self.main.radioButton_custom_geom_point.setChecked(True)

    def _on_custom_polygon_clicked(self):
        # when Polygon, force file format to be Shape
        self.main.radioButton_custom_type_shp.setChecked(True)

    def _show_import_history(self):
        directory = self.main.FileWidgetSeamlessDir.filePath()
        if not directory:
            QMessageBox.information(self.main, "取り込み履歴", "シームレスフォルダーを指定してください。")
            return
        try:
            show_import_history(self.main, directory)
        except (OSError, ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self.main, "取り込み履歴", str(error))

    def _review(self, hazard, sources):
        return review_import_sources(self.main, hazard, sources)

    def run(self):
        directory = self.main.FileWidgetSeamlessDir.filePath()
        if not directory:
            QMessageBox.information(self.main, "エラー", "シームレスフォルダーを指定してください。")
            return

        if any(widget.filePath() for widget in (
            self.main.QgsFileWidget_kozui, self.main.QgsFileWidget_tsunami,
            self.main.QgsFileWidget_surge, self.main.QgsFileWidget_sediments,
            self.main.QgsFileWidget_tochiriyou,
        )):
            try:
                check_cache_folder(directory)
            except ValueError as error:
                QMessageBox.warning(self.main, "キャッシュ保存先", str(error))
                return

        self.seamless_processed = []
        self.import_errors = []
        imports = (
            ("洪水", self.main.QgsFileWidget_kozui, self.preprocess_kozui),
            ("土砂災害警戒区域", self.main.QgsFileWidget_sediments, self.preprocess_sediments),
            ("津波", self.main.QgsFileWidget_tsunami, self.preprocess_tsunami),
            ("地すべり", self.main.QgsFileWidget_jisuberi, self.preprocess_jisuberi),
            ("災害危険区域", self.main.QgsFileWidget_saigai, self.preprocess_saigai),
            ("高潮", self.main.QgsFileWidget_surge, self.preprocess_surge),
            ("地震", self.main.QgsFileWidget_earthquake, self.preprocess_earthquake),
            ("傾斜度", self.main.QgsFileWidget_slope, self.preprocess_slope),
            ("土地利用", self.main.QgsFileWidget_tochiriyou, self.preprocess_tochiriyou),
            ("市区町村", self.main.QgsFileWidget_shikuchoson, self.preprocess_shikuchoson),
        )
        for hazard, widget, preprocess in imports:
            if widget.filePath():
                try:
                    preprocess(widget.filePath(), directory)
                except Exception as error:
                    self.import_errors.append(f"{hazard} · {error}")

        message = "\n".join(self.seamless_processed)
        if self.import_errors:
            message += "\n\n取り込み・処理できなかったデータ\n" + "\n".join(self.import_errors)
        QMessageBox.information(self.main, "処理結果", message.strip() or "データがありませんでした。")

    def _report_result(self, filename, result):
        message = f"{filename}　取り込み {result.imported}件、スキップ {result.skipped}件"
        if result.cancelled:
            message += "（取り込み中止）"
        self.seamless_processed.append(message)
        self.import_errors.extend(f"{filename} · {error}" for error in result.errors)
        return result.imported

    def _with_tile_progress(self, label, prepare):
        progress = QProgressDialog(f"{label}を準備しています", "", 0, 0, self.main)
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModal)
        progress.setAutoClose(False)
        progress.setAutoReset(False)
        progress.show()
        progress.setValue(0)

        def report(completed, total):
            progress.setLabelText(f"{label}を準備しています（{completed} / {total}）")
            progress.setMaximum(total)
            progress.setValue(completed)

        try:
            return prepare(report)
        finally:
            progress.close()

    def _prepare_tiles(self, path, tile_class, label):
        master = QgsVectorLayer(path, "seamless_master", "ogr")
        self._with_tile_progress(label, tile_class(master).prepare)

    def _prepare_inundation_updates(self, path, field, label):
        completed, errors = self._with_tile_progress(
            label, lambda report: prepare_imported_inundation_tiles(path, field, report),
        )
        if completed:
            self.seamless_processed.append(f"{label}　更新 {completed}区画")
        self.import_errors.extend(f"{label} · {error}" for error in errors)

    def preprocess_tochiriyou(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_LANDUSE_2021
        result = import_landuse_2021(root_directory, output_directory, review=self._review)
        if self._report_result(filename, result):
            self._prepare_tiles(os.path.join(output_directory, filename), LanduseTiles, "陸域ポリゴンの区画")

    def preprocess_kozui(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_FLOOD
        path = os.path.join(output_directory, filename)
        result = import_flood_files(root_directory, path, review=self._review)
        self._report_result(filename, result)
        if not result.cancelled:
            self._prepare_inundation_updates(path, field_kozui, "洪水の浸水区画")

    def preprocess_sediments(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_SEDIMENTS
        output_path = os.path.join(output_directory, filename)
        result = import_sediment_files(root_directory, output_path, review=self._review)
        if self._report_result(filename, result):
            self._prepare_tiles(output_path, SedimentTiles, "土砂災害警戒区域の区画")

    def preprocess_tsunami(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_TSUNAMI
        path = os.path.join(output_directory, filename)
        result = import_tsunami_files(root_directory, path, review=self._review)
        self._report_result(filename, result)
        if not result.cancelled:
            self._prepare_inundation_updates(path, field_tsunami, "津波の浸水区画")

    def _preprocess_polygons(self, root, directory, filename, hazard):
        result = import_vectors(root, os.path.join(directory, filename), hazard, review=self._review)
        self._report_result(filename, result)

    def preprocess_jisuberi(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_LANDSLIP, "地すべり")

    def preprocess_saigai(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_DISASTER, "災害危険区域")

    def preprocess_surge(self, root_directory: str, output_directory: str):
        path = os.path.join(output_directory, SEAMLESS_FILE_SURGE)
        result = import_surge_files(root_directory, path, review=self._review)
        self._report_result(SEAMLESS_FILE_SURGE, result)
        if not result.cancelled:
            self._prepare_inundation_updates(path, field_tokyo_surge, "東京湾の高潮の浸水区画")

    def preprocess_earthquake(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_EARTHQUAKE, "地震")

    def preprocess_slope(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_SLOPE, "傾斜度")

    def preprocess_shikuchoson(self, root_directory: str, output_directory: str):
        extracted_dir = os.path.join(root_directory, "temp")

        if not os.path.exists(extracted_dir):
            unpack_zips_from_dir(root_directory, extracted_dir)
        shapefiles = get_shapefiles_from_dir(root_directory)

        if len(shapefiles) != 1:
            error_message = "エラーが発生しました。\n\n"
            error_message += "1 shapefile is required for shikuchoson\n"
            error_message += str(len(shapefiles)) + " shapefiles found."
            QMessageBox.information(None, "エラー", error_message)
            shutil.rmtree(extracted_dir)
            return

        layer_name = os.path.splitext(os.path.basename(shapefiles[0]))[0]
        tmp_cities_file = os.path.join(output_directory, "tmp_cities.gpkg")
        # reproject to EPSG:3857 and order by GCODE
        sql = "SELECT ST_Union(geometry) AS geometry,* "
        sql += f"FROM {layer_name} WHERE KNAME != '' GROUP BY GCODE ORDER BY GCODE"
        cmd = (
            f"ogr2ogr -lco ENCODING=UTF-8 -nln tmp_cities -t_srs EPSG:3857 -f GPKG "
            f'-nlt PROMOTE_TO_MULTI -dialect sqlite -sql "{sql}" '
            f"{tmp_cities_file}"
            f" {shapefiles[0]}"
        )
        subprocess.run(
            cmd,
            shell=True,
            check=True,
        )

        # calculate bounding box and save to CSV
        sql = "SELECT GCODE,KNAME,NAME,KKANA,KANA,"
        sql += "ST_MinX(geometry) AS x_min, ST_MaxX(geometry) AS x_max, "
        sql += "ST_MinY(geometry) AS y_min, ST_MaxY(geometry) AS y_max, "
        sql += "ST_X(ST_PointOnSurface(geometry)) as center_x, "
        sql += "ST_Y(ST_PointOnSurface(geometry)) as center_y "
        sql += "FROM tmp_cities"

        cmd = (
            f"ogr2ogr {os.path.join(output_directory,SEAMLESS_FILE_CITIES)} "
            f"{tmp_cities_file} "
            f'-nlt PROMOTE_TO_MULTI -dialect sqlite -sql "{sql}" '
            f"-f CSV "
        )
        subprocess.run(
            cmd,
            shell=True,
            check=True,
        )

        # remove tmp files
        os.remove(tmp_cities_file)
        self.seamless_processed.append(SEAMLESS_FILE_CITIES)

    def preprocess_custom(self, root_directory: str, output_directory: str):
        if self.main.custom_seamless_filename.text() == "":
            message = "追加災害のシームレスファイル名が記入していません。"
            QMessageBox.information(None, "お知らせ", message)
            return

        custom_seamless_filename = self.main.custom_seamless_filename.text() + ".gpkg"

        extracted_dir = os.path.join(root_directory, "temp")
        if not os.path.exists(extracted_dir):
            unpack_zips_from_dir(root_directory, extracted_dir)

        # Shapefile case
        if self.main.radioButton_custom_type_shp.isChecked():
            extracted_shapefiles = get_shapefiles_from_dir(extracted_dir)

            # get only point shapefiles
            if self.main.radioButton_custom_geom_polygon.isChecked():
                geom_type = "POLYGON"
            if self.main.radioButton_custom_geom_point.isChecked():
                geom_type = "POINT"

            shapefiles = []
            for shapefile in extracted_shapefiles:
                if geom_type_from_shp(shapefile) == geom_type:
                    shapefiles.append(shapefile)

            if len(shapefiles) == 0:
                message = f"No {geom_type} shapefile in 追加災害 directory"
                QMessageBox.information(None, "お知らせ", message)
                shutil.rmtree(extracted_dir)
                return

            # merge all shp to gpkg
            merge_shapefiles(
                shapefiles, os.path.join(output_directory, custom_seamless_filename)
            )

        # CSV case (point only)
        if self.main.radioButton_custom_type_csv.isChecked():
            if (
                self.main.custom_csv_column_x.text() == ""
                or self.main.custom_csv_column_y.text() == ""
            ):
                message = "CSVの対象カラムが記入していません。"
                QMessageBox.information(None, "お知らせ", message)
                shutil.rmtree(extracted_dir)
                return

            csvfiles = []
            for root, dirs, files in os.walk(extracted_dir):
                csv_files = glob.glob(os.path.join(root, "*.csv"))
                csvfiles.extend(csv_files)

            if len(csvfiles) == 0:
                message = "追加災害フォルダーにCSVファイルが存在しません。"
                QMessageBox.information(None, "お知らせ", message)
                shutil.rmtree(extracted_dir)
                return

            # get only CSV with target columns
            x_col = self.main.custom_csv_column_x.text()
            y_col = self.main.custom_csv_column_y.text()

            for csv_file in csvfiles:
                with open(csv_file, "r", newline="", encoding="utf-8") as file:
                    reader = csv.reader(file)

                    # Read the header row
                    header = next(reader, None)

                    # Check if 'x' and 'y' columns are present
                    if x_col in header and y_col in header:
                        custom_csv_file = csv_file

            if not custom_csv_file:
                message = "No valid CSV file in 追加災害 directory."
                QMessageBox.information(None, "お知らせ", message)
                shutil.rmtree(extracted_dir)
                return

            cmd = (
                f"ogr2ogr -t_srs EPSG:3857 -f GPKG "
                f"-oo X_POSSIBLE_NAMES={x_col} -oo Y_POSSIBLE_NAMES={y_col}"
                f" -nln {custom_seamless_filename.split('.')[0]}"
                f" {os.path.join(output_directory, custom_seamless_filename)}"
                f" {custom_csv_file} -s_srs EPSG:4326"
            )

            subprocess.run(
                cmd,
                shell=True,
                check=True,
            )

        shutil.rmtree(extracted_dir)
        self.seamless_processed.append(custom_seamless_filename)
