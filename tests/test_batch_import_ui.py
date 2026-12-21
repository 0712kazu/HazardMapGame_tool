"""Exercise HMG's import buttons on disposable masters in a dedicated QGIS profile."""
import json
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from qgis.core import QgsSettings
from qgis.PyQt.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton, QTableWidget,
)

from converter.import_history import import_history
from ui.job_progress import JobProgress, JobResult


def _zip(folder, name, members):
    path = folder / (name + ".zip")
    with ZipFile(path, "w") as z:
        for filename, x, attributes in members:
            z.writestr(filename + ".geojson", json.dumps({
                "type": "FeatureCollection",
                "crs": {"type": "name", "properties": {"name": "EPSG:3857"}},
                "features": [{"type": "Feature", "properties": attributes, "geometry": {
                    "type": "Polygon", "coordinates": [
                        [[x, 41], [x+18, 41], [x+18, 59], [x, 59], [x, 41]]],
                }}],
            }))
    return path


def check_batch(window, root):
    """Only synthetic non-flood data may be published by this test."""
    from ui.main_window import MainWindow
    from converter import processing_data
    master, data, src, other, archive = (root / s for s in ("m", "d", "s", "o", "a"))
    for folder in (master, data, src, other, archive):
        folder.mkdir()
    w = window
    assert not w.publish_after_import.isChecked() and not w.archive_after_import.isChecked()
    assert not w.archive_folder.isEnabled()
    w.FileWidgetSeamlessDir.setFilePath(str(master))
    w.cache_folder.setFilePath(str(data))
    w.QgsFileWidget_tsunami.setFilePath(str(src))
    w.archive_after_import.click()
    assert w.archive_folder.isEnabled()
    w.archive_folder.setFilePath(str(archive))
    w.publish_after_import.click()
    assert w.publish_after_import.isChecked()
    reports, totals, reviews, stages, warnings = [], [], [], [], []
    stop = ""
    action = ""
    progress = JobProgress.update_progress
    publish = processing_data.publish

    def guarded_publish(m, d, keys):
        assert set(keys) <= {"a40", "a46"}
        return publish(m, d, keys)

    def monitor(job, phase="", done=0, total=0, detail=""):
        if job.overall.text():
            totals.append(job.overall.text())
        if job.step.text():
            stages.append(job.step.text())
        if stop == "import" and not job.publish and phase == "展開・入力確認" and done == 1:
            job.stop.click()
        if stop == "data" and job.publish and phase == "区画を作成・更新" and done == 1:
            job.stop.click()
        progress(job, phase, done, total, detail)

    def dialog(d):
        if isinstance(d, JobResult):
            report = [d.windowTitle(), d.findChild(QLabel).text()]
            button = d.findChild(QPushButton, "copy_errors")
            if button:
                clipboard = Mock()
                with patch.object(QApplication, "clipboard", return_value=clipboard):
                    button.click()
                report.append(clipboard.setText.call_args[0][0])
            reports.append(report)
            return QDialog.Accepted
        table = d.findChild(QTableWidget)
        if table is None:
            if d.windowTitle() == "処理用データを作成・更新":
                d.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok).click()
                return d.result()
            return QDialog.Rejected
        reviews.append(table.rowCount())
        ok = d.findChild(QDialogButtonBox).button(QDialogButtonBox.Ok)
        if action == "conflict":
            assert "相違" in table.item(0, 4).text() or "年度" in table.item(0, 4).text()
            assert table.item(0, 2).text() == "山梨県（19）"
            ok.click()
            assert warnings and not d.result()
            table.item(0, 3).setText("2023")
        ok.click()
        return d.result()

    def run(status):
        before = len(reports)
        w.pushButton_run_2.click()
        assert len(reports) == before + 1 and status in reports[-1][0], reports[-1:]
        return reports[-1]

    ts = {"A40_003": "0.5m以上〜1.0m未満", "A40_002": "14"}
    index = data / "index.json"
    with patch.object(QDialog, "exec", dialog), patch.object(JobProgress, "update_progress", monitor), \
            patch.object(processing_data, "publish", guarded_publish), \
            patch.object(QMessageBox, "warning", side_effect=lambda _, title, msg: warnings.append(msg)):
        w.QgsFileWidget_jisuberi.setFilePath(str(other))
        first = _zip(src, "A40-20_14", [("A40-20_14", 1, ts)])
        original = first.read_bytes()
        second = _zip(other, "A46-a-15_12", [("A46-a-15_12", 5, {"A46-a_001": 1})])
        summary = run("完了")
        assert reviews == [2] and any("ZIP 2/2" in s and "2/2 件" in s and "100%" in s for s in totals), totals
        assert any(s.startswith("1/2") for s in stages) and any(s.startswith("2/2") for s in stages)
        assert not first.exists() and not second.exists()
        assert (archive / "a40_tsunami/2020" / first.name).read_bytes() == original
        assert (archive / "a46_landslip/2015" / second.name).is_file()
        assert set(json.loads(index.read_text(encoding="utf-8"))["layers"]) == {"a40", "a46"}
        assert len(import_history(master)) == 2 and "ZIP移動" in summary[1]
        w.QgsFileWidget_jisuberi.setFilePath("")
        initial = index.read_bytes()
        batch = _zip(src, "A40-21_14", [("A40-21_14_a", 20001, ts), ("A40-21_14_b", 40001, ts)])
        stop = "import"
        stopped = run("中止")
        assert batch.exists() and len(import_history(master)) == 3 and index.read_bytes() == initial, stopped
        assert "1/2 件" in stopped[1] and "100%" not in stopped[1], stopped
        stop = "data"
        stopped = run("中止")
        assert "処理用データ" in stopped[0] and "スキップ 1件" in stopped[1], stopped
        assert not batch.exists() and len(import_history(master)) == 4 and index.read_bytes() == initial
        stop = ""
        w.pushButton_publish.click()
        assert index.read_bytes() != initial and "完了" in reports[-1][0], reports[-1]
        previous = index.read_bytes()
        bad = _zip(src, "A40-22_14", [("A40-22_14", 101, {"A40_003": "区分不明"})])
        failed = run("エラーあり")
        assert "区分不明" in failed[-1] and bad.exists() and len(import_history(master)) == 4, failed
        assert index.read_bytes() == previous
        _zip(src, "A40-22_14", [("A40-22_14", 101, ts)])
        run("完了")
        assert not bad.exists() and len(import_history(master)) == 5
        w.publish_after_import.click()
        w.QgsFileWidget_tsunami.setFilePath("")
        w.QgsFileWidget_kozui.setFilePath(str(src))
        conflict = _zip(src, "A31-23_19", [("A31-10-24_1900010001", 1, {"A31_105": 1})])
        action = "conflict"
        mismatch = run("エラーあり")
        assert conflict.exists() and "年度不一致" in mismatch[-1], mismatch
        assert any(r[2:4] == ("山梨県（19）", 2023) for r in import_history(master))
        assert not (data / "a31").exists()
        QgsSettings().sync()
        reopened = MainWindow()
        try:
            assert Path(reopened.FileWidgetSeamlessDir.filePath()).resolve() == master.resolve()
            assert not reopened.publish_after_import.isChecked() and not reopened.archive_after_import.isChecked()
        finally:
            reopened.close()
    logs = [p for directory in (master, data) for p in directory.glob("logs/*.txt")]
    assert logs and all("処理終了" in p.read_text(encoding="utf-8") for p in logs)
    return dict(reviews=reviews, logs=len(logs), reports=[r[0] for r in reports],
                progress=next(s for s in totals if "ZIP 2/2" in s), warning=warnings[0])


def test_batch_import_ui(plugin, tmp_path):
    from ui.main_window import MainWindow

    settings = QgsSettings()
    keys = ("hazard_map_game_tool/master_folder", "hazard_map_game_tool/cache_folder")
    saved = {key: settings.value(key) for key in keys if settings.contains(key)}
    try:
        for key in keys:
            settings.remove(key)
        with patch("ui.hmg_data_classifier.ensure_hmg_basemaps"), \
                patch("ui.hmg_data_generator.ensure_hmg_basemaps"):
            window = MainWindow()
            try:
                window.show()
                QApplication.processEvents()
                check_batch(window, tmp_path)
            finally:
                window.close()
    finally:
        for key in keys:
            if key in saved:
                settings.setValue(key, saved[key])
            else:
                settings.remove(key)
