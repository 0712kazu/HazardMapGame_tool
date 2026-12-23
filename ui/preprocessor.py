import glob
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
import os
import sqlite3
import shutil
import subprocess
import csv
from time import monotonic

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QLabel,
    QMessageBox, QProgressDialog, QPushButton, QVBoxLayout,
)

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
)
from converter import job_progress, processing_data
from converter.flood_import import import_flood_files
from converter.landuse import import_landuse_2021
from converter.seamless_import import ImportResult, import_vectors, plan_inputs, _stamp
from converter.zip_delivery import archive_folder, archive_zip, extract_member, file_hash
from converter.sediment_tiles import import_sediment_files
from converter.tsunami_import import import_surge_files, import_tsunami_files
from ui.job_progress import JobProgress, JobResult
from ui.import_history import review_import_sources, show_import_history
from hmg_utils import (
    get_shapefiles_from_dir,
    unpack_zips_from_dir,
    geom_type_from_shp,
    merge_shapefiles,
)


def _city_conversion(args):
    # Keep the elapsed time visible while ogr2ogr is busy dissolving polygons.
    with subprocess.Popen(args, stderr=subprocess.PIPE) as process:
        while True:
            try:
                _, stderr = process.communicate(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                job_progress.report()
        if process.returncode:
            raise RuntimeError(stderr.decode(errors="replace").strip()
                               or f"ogr2ogr 終了コード {process.returncode}")


class Preprocessor:
    def __init__(self, main: QDialog):
        self.main = main
        self.main.setWindowFlags(
            Qt.WindowMinimizeButtonHint
            | Qt.WindowCloseButtonHint
            | Qt.WindowMaximizeButtonHint
        )

        self.main.archive_after_import.toggled.connect(self.main.archive_folder.setEnabled)
        self.main.archive_folder.lineEdit().setPlaceholderText("移動先（入力の外）／種類・年度ごとに保存")
        self.options = {}
        self.main.pushButton_run_2.clicked.connect(self.run)
        self.main.pushButton_run_2.setText("マスターに取り込む")
        self.main.pushButton_publish.clicked.connect(self.publish_data)
        self.main.pushButton_export_processing_zip.clicked.connect(self.export_processing_zip)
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
        self.import_dialog = None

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
        return review_import_sources(self.import_dialog or self.main, hazard, sources)

    def run(self):
        directory = self.main.FileWidgetSeamlessDir.filePath()
        if not directory:
            QMessageBox.information(self.main, "エラー", "シームレスフォルダーを指定してください。")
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
        selected = [(hazard, widget.filePath(), preprocess)
                    for hazard, widget, preprocess in imports if widget.filePath()]
        if not selected:
            QMessageBox.information(self.main, "マスターの取り込み", "取り込むデータを選択してください。")
            return
        chain = self.main.publish_after_import.isChecked()
        archive = self.main.archive_after_import.isChecked()
        destination = self.main.cache_folder.filePath()
        archive_root = self.main.archive_folder.filePath()
        names = {v[0]: k for k, v in processing_data.SOURCES.items()}
        names["高潮"] = "a49"
        keys = [names[label] for label, _, _ in selected]
        job = JobProgress(self.main, directory)
        job.defer_success = chain
        if chain:
            job.step.setText("1/2　マスター取り込み → 処理用データ作成")
        with job.running():
            self.import_dialog = job
            try:
                if chain:
                    if processing_data.folder(directory) == processing_data.folder(destination):
                        raise ValueError("マスターと処理用データの保存先を分けてください。")
                    processing_data.status(directory, destination)
                    with TemporaryDirectory(dir=destination):
                        pass
                if archive:
                    if not archive_root or not Path(archive_root).is_absolute():
                        raise ValueError("取り込み済みZIPの移動先を指定してください。")
                    inputs = [Path(path).resolve() for _, path, _ in selected]
                    if len(set(inputs)) != len(inputs):
                        raise ValueError("ZIP移動時はデータの種類ごとに入力フォルダーを分けてください。")
                    for path in inputs:
                        archive_folder(path, archive_root)
                    Path(archive_root).mkdir(parents=True, exist_ok=True)
                    with TemporaryDirectory(dir=archive_root):
                        pass
                plans = []
                for index, (hazard, path, _) in enumerate(selected, 1):
                    job.begin(hazard, index, len(selected))
                    formats = (".shp",) if hazard in ("土地利用", "市区町村") else (".shp", ".geojson")
                    plans.append(plan_inputs(path, hazard, formats, cancelled=lambda: job.cancelled))
                    if job.cancelled:
                        return
                job.set_plan(plans)
                items = [item for plan in plans for d in plan for item in d.items]
                if items:
                    overview = "・".join(label for label, _, _ in selected)
                    if chain:
                        overview += f" → 処理用 {destination}"
                    if archive:
                        overview += f" ／ ZIP移動先 {archive_root}"
                    if not self._review(overview, items):
                        job.cancelled = True
                        return
                for index, (hazard, path, preprocess) in enumerate(selected, 1):
                    if job.cancelled:
                        break
                    job.begin(hazard, index, len(selected))
                    if job.cancelled:
                        break
                    job.log(f"入力　{path}")
                    self.options = dict(deliveries=plans[index-1], progress=job.totals,
                                        cancelled=lambda: job.cancelled,
                                        archive_dir=(Path(archive_root) / Path(processing_data.SOURCES[keys[index-1]][1]).stem
                                                     if archive else None))
                    try:
                        preprocess(path, directory)
                    except Exception as error:
                        job.log(f"{hazard} 取り込みエラー　{error}")
                        self.import_errors.append(f"{hazard} · {error}")
            finally:
                self.options = {}
                self.import_dialog = None
                job.errors.extend(self.import_errors)
                job.results.extend(self.seamless_processed)
                if not chain or job.errors or job.cancelled:
                    job.results.append("処理用データは変更していません。必要に応じて手動で更新してください。")
        if chain and not job.errors and not job.cancelled:
            self._publish(directory, destination, keys, job.summary)

    def _report_result(self, filename, result):
        message = f"{filename}　取り込み {result.imported}件、スキップ {result.skipped}件"
        if result.archived:
            message += f"、ZIP移動 {result.archived}件"
        if result.cancelled:
            message += "（取り込み中止）"
            if self.import_dialog:
                self.import_dialog.cancelled = True
        self.seamless_processed.append(message)
        self.import_errors.extend(f"{filename} · {error}" for error in result.errors)
        return result.imported

    def publish_data(self):
        master = self.main.FileWidgetSeamlessDir.filePath()
        destination = self.main.cache_folder.filePath()
        try:
            states = processing_data.status(master, destination)
            if not states:
                raise ValueError("指定したフォルダーに対象のマスターがありません。")
            dialog = QDialog(self.main)
            dialog.setWindowTitle("処理用データを作成・更新")
            layout = QVBoxLayout(dialog)
            layout.addWidget(QLabel(f"保存先　{destination}"))
            layout.addWidget(QLabel("対象を選択してください。途中保存した区画も、変更がなければ再利用します。"))
            checks = {}
            for key, state in states.items():
                check = QCheckBox(f"{processing_data.SOURCES[key][0]}　（{state}）")
                check.setChecked(state != "作成済み")
                layout.addWidget(check)
                checks[key] = check
            buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
            start = buttons.button(QDialogButtonBox.Ok)
            start.setText("選択したデータを作成・更新")
            def update_start():
                start.setEnabled(any(check.isChecked() for check in checks.values()))
            for check in checks.values():
                check.toggled.connect(update_start)
            update_start()
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            if not dialog.exec():
                return
            keys = [key for key, check in checks.items() if check.isChecked()]
            self._publish(master, destination, keys)
        except Exception as error:
            dialog = JobResult(self.main, "処理用データ", "保存先とマスターを確認してください。", str(error))
            dialog.exec()
            dialog.deleteLater()

    def export_processing_zip(self):
        directory = self.main.cache_folder.filePath()
        try:
            root = processing_data.folder(directory)
            processing_data.ProcessingData(root)
        except (OSError, ValueError) as error:
            QMessageBox.warning(self.main, "処理用データのZIP出力", str(error))
            return

        picker = QFileDialog(self.main, "処理用データのZIP保存先")
        picker.setAcceptMode(QFileDialog.AcceptSave)
        picker.setNameFilter("ZIP (*.zip)")
        picker.setDefaultSuffix("zip")
        picker.setDirectory(str(root.parent))
        picker.selectFile(f"{root.name}.zip")
        if not picker.exec():
            return
        destination = picker.selectedFiles()[0]

        dialog = QProgressDialog("ZIPを書き出しています…", "中止", 0, 1000, self.main)
        dialog.setWindowTitle("処理用データのZIP出力")
        dialog.setWindowModality(Qt.WindowModal)
        dialog.setMinimumDuration(0)
        dialog.setAutoClose(False)
        dialog.setAutoReset(False)
        last_update = 0.0

        def progress(done, total, name):
            nonlocal last_update
            now = monotonic()
            if now - last_update >= 0.1 or done == total:
                dialog.setLabelText(f"ZIPを書き出しています…\n{name}")
                dialog.setValue(done * 1000 // max(total, 1))
                last_update = now
            if dialog.wasCanceled():
                raise InterruptedError()

        error_message = None
        try:
            processing_data.export_zip(
                root, destination,
                custom_name=self.main.custom_hmg_seamlessfilename.text().strip(),
                progress=progress,
            )
        except InterruptedError:
            return
        except (OSError, ValueError) as error:
            error_message = str(error)
        finally:
            dialog.close()
            dialog.deleteLater()
        if error_message is not None:
            QMessageBox.warning(self.main, "処理用データのZIP出力", error_message)
            return
        QMessageBox.information(
            self.main, "処理用データのZIP出力",
            f"保存しました。\n{destination}\n\n採点する端末で展開し、index.json のあるフォルダーを指定してください。",
        )

    def _publish(self, master, destination, keys, summary=None):
        job = JobProgress(self.main, destination, publish=True)
        if summary:
            job.step.setText("2/2　マスター取り込み完了 → 処理用データ作成")
            job.results.extend(["", "マスター取り込み結果", *summary, "", "処理用データ"])
        with job.running():
            job.log(f"マスター　{master}")
            try:
                for index, key in enumerate(keys, 1):
                    label = processing_data.SOURCES[key][0]
                    job.begin(label, index, len(keys))
                    counts = processing_data.publish(master, destination, [key])
                    job.results.append(f"{label}　作成・更新 {counts[label]}ファイル")
            finally:
                self.main.hmg_data_generator._set_shikuchoson_csv_data()

    def preprocess_tochiriyou(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_LANDUSE_2021
        result = import_landuse_2021(root_directory, output_directory, **self.options)
        self._report_result(filename, result)

    def preprocess_kozui(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_FLOOD
        path = os.path.join(output_directory, filename)
        result = import_flood_files(root_directory, path, **self.options)
        self._report_result(filename, result)

    def preprocess_sediments(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_SEDIMENTS
        output_path = os.path.join(output_directory, filename)
        result = import_sediment_files(root_directory, output_path, **self.options)
        self._report_result(filename, result)

    def preprocess_tsunami(self, root_directory: str, output_directory: str):
        filename = SEAMLESS_FILE_TSUNAMI
        path = os.path.join(output_directory, filename)
        result = import_tsunami_files(root_directory, path, **self.options)
        self._report_result(filename, result)

    def _preprocess_polygons(self, root, directory, filename, hazard):
        result = import_vectors(root, os.path.join(directory, filename), hazard, **self.options)
        self._report_result(filename, result)

    def preprocess_jisuberi(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_LANDSLIP, "地すべり")

    def preprocess_saigai(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_DISASTER, "災害危険区域")

    def preprocess_surge(self, root_directory: str, output_directory: str):
        path = os.path.join(output_directory, SEAMLESS_FILE_SURGE)
        result = import_surge_files(root_directory, path, **self.options)
        self._report_result(SEAMLESS_FILE_SURGE, result)

    def preprocess_earthquake(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_EARTHQUAKE, "地震")

    def preprocess_slope(self, root_directory: str, output_directory: str):
        self._preprocess_polygons(root_directory, output_directory, SEAMLESS_FILE_SLOPE, "傾斜度")

    def preprocess_shikuchoson(self, root_directory: str, output_directory: str):
        plans = self.options.get("deliveries") or plan_inputs(root_directory, "市区町村", (".shp",))
        if len(plans) != 1 or len(plans[0].items) != 1 or plans[0].error:
            raise ValueError("市区町村はShapefile一式を1組だけ指定してください。")
        delivery = plans[0]
        item, = delivery.items
        archive = delivery.archive
        result = ImportResult()
        if self.import_dialog:
            self.import_dialog.totals(0, int(bool(archive)), 0, 1, result, item.filename)
        with TemporaryDirectory(dir=output_directory, prefix="city-") as directory:
            path = item.path
            if archive:
                if _stamp(archive) != delivery.stamp:
                    raise ValueError("確認後に市区町村ZIPが変更されました。")
                digest = file_hash(archive)
                with ZipFile(archive) as z:
                    path = extract_member(z, item.variants[0], Path(directory) / "s")
            if self.import_dialog and self.import_dialog.cancelled:
                return
            self._convert_city(path, directory)
            if self.import_dialog and self.import_dialog.cancelled:
                return
            (Path(directory) / SEAMLESS_FILE_CITIES).replace(Path(output_directory) / SEAMLESS_FILE_CITIES)
        result.imported = 1
        try:
            if archive and self.options.get("archive_dir"):
                result.archived = int(archive_zip(
                    archive, self.options["archive_dir"], item.year, digest, self.options["cancelled"]
                ))
        except (ValueError, OSError) as error:
            result.add_error(str(error))
        if self.import_dialog:
            self.import_dialog.totals(int(bool(archive)), int(bool(archive)), 1, 1, result, "")
        self._report_result(SEAMLESS_FILE_CITIES, result)

    def _convert_city(self, path, output_directory):
        layer_name = '"' + path.stem.replace('"', '""') + '"'
        tmp_cities_file = os.path.join(output_directory, "tmp_cities.gpkg")
        # reproject to EPSG:3857 and order by GCODE
        sql = "SELECT ST_Union(geometry) AS geometry,* "
        sql += f"FROM {layer_name} WHERE KNAME != '' GROUP BY GCODE ORDER BY GCODE"
        job_progress.report("市区町村を変換", 0, 2, "区域を統合")
        _city_conversion([
            "ogr2ogr", "-lco", "ENCODING=UTF-8", "-nln", "tmp_cities", "-t_srs", "EPSG:3857",
            "-f", "GPKG", "-nlt", "PROMOTE_TO_MULTI", "-dialect", "sqlite", "-sql", sql,
            tmp_cities_file, str(path),
        ])

        # calculate bounding box and save to CSV
        sql = "SELECT GCODE,KNAME,NAME,KKANA,KANA,"
        sql += "ST_MinX(geometry) AS x_min, ST_MaxX(geometry) AS x_max, "
        sql += "ST_MinY(geometry) AS y_min, ST_MaxY(geometry) AS y_max, "
        sql += "ST_X(ST_PointOnSurface(geometry)) as center_x, "
        sql += "ST_Y(ST_PointOnSurface(geometry)) as center_y "
        sql += "FROM tmp_cities"

        job_progress.report("市区町村を変換", 1, 2, "範囲と中心点をCSVに保存")
        _city_conversion([
            "ogr2ogr", os.path.join(output_directory, SEAMLESS_FILE_CITIES), tmp_cities_file,
            "-nlt", "PROMOTE_TO_MULTI", "-dialect", "sqlite", "-sql", sql, "-f", "CSV",
        ])
        job_progress.report("市区町村を変換", 2, 2)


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
