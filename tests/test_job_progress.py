from unittest.mock import Mock, patch

from qgis.PyQt.QtWidgets import QApplication, QPushButton

from converter.job_progress import report
from ui.job_progress import JobProgress, JobResult, data_size, duration


def test_master_progress_error_and_log(qgis_app, tmp_path):
    assert duration(3661) == "01:01:01"
    job = JobProgress(None, tmp_path)
    clipboard = Mock()

    def copy_error(dialog):
        with patch.object(QApplication, "clipboard", return_value=clipboard):
            dialog.findChild(QPushButton, "copy_errors").click()

    with patch.object(JobResult, "exec", copy_error), job.running():
        job.begin("洪水", 1, 1)
        report("入力を確認", 1, 2, "sample.geojson")
        visible = job.label.text()
        live = job.log_path.read_text(encoding="utf-8")
        raise ValueError("未対応の浸水区分 99")

    assert "50%" in visible
    assert "sample.geojson" in live and "50%" in live and "処理終了" not in live
    assert "QGIS" in live and "HMG" in live
    message = clipboard.setText.call_args[0][0]
    assert "未対応の浸水区分 99" in message and "sample.geojson" in message
    log, = (tmp_path / "logs").glob("master_*.txt")
    text = log.read_text(encoding="utf-8")
    assert text.startswith(live) and text.rstrip().endswith("処理終了")
    assert message in text and "所要時間" in text and "エラーあり" in text
    assert data_size(tmp_path, False) == 0


def test_data_progress_size_and_stop(qgis_app, tmp_path):
    (tmp_path / "index.json").write_bytes(b"{}")
    (tmp_path / "a31").mkdir()
    job = JobProgress(None, tmp_path, publish=True)
    with patch.object(JobResult, "exec", return_value=1), job.running():
        job.begin("洪水", 1, 1)
        (tmp_path / "a31/a31_1_2_c.gpkg").write_bytes(b"123")
        (tmp_path / "a31/backup.gpkg").write_bytes(b"backup")
        job.stop.click()
        report("対象区画を特定", 1, 2)
        raise AssertionError("中止されませんでした")
    log, = (tmp_path / "logs").glob("data_*.txt")
    text = log.read_text(encoding="utf-8")
    assert "（中止）" in text and "今回の増減　+3 B" in text and "エラー\nなし" in text
    assert data_size(tmp_path, True) == 5


def test_log_failure_does_not_interrupt_job(qgis_app, tmp_path):
    (tmp_path / "logs").write_text("occupied", encoding="utf-8")
    job = JobProgress(None, tmp_path, publish=True)
    completed = False
    with patch.object(JobResult, "exec", return_value=1), job.running():
        job.begin("洪水", 1, 1)
        completed = True
    assert completed and "ログを保存できませんでした" in job.errors[0]
    assert (tmp_path / "logs").read_text(encoding="utf-8") == "occupied"
