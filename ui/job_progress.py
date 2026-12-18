"""Shared progress and local run reports for the two manual data operations."""
from configparser import ConfigParser, Error as ConfigError
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import platform
from time import monotonic

from qgis.core import Qgis
from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar,
    QPushButton, QVBoxLayout,
)

from converter import job_progress, processing_data


def duration(seconds):
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}"


def capacity(size):
    for unit in ("B", "KB", "MB", "GB"):
        if abs(size) < 1000 or unit == "GB":
            return f"{size:,} B" if unit == "B" else f"{size:,.2f} {unit}"
        size /= 1000


def data_size(root, publish):
    """Count final data files only. Logs, temporary staging and backups are excluded."""
    if not publish:
        paths = processing_data.sources(root).values()
    else:
        paths = [root / "index.json"]
        for key in processing_data.SOURCES:
            if key in processing_data.COPIES:
                paths.append(processing_data._file(root, key, ""))
            else:
                paths.extend((root / key).glob(f"{key}_*_c.gpkg"))
    return sum(p.stat().st_size for p in paths if p.is_file())


class JobResult(QDialog):
    def __init__(self, parent, title, summary, errors):
        super().__init__(parent)
        self.setWindowTitle(title)
        layout = QVBoxLayout(self)
        label = QLabel(summary)
        label.setTextFormat(Qt.PlainText)
        label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        label.setWordWrap(True)
        label.setMinimumWidth(450)
        layout.addWidget(label)
        buttons = QHBoxLayout()
        if errors:
            details = QPlainTextEdit()
            details.setPlainText(errors)
            details.setReadOnly(True)
            layout.addWidget(details)
            copy = QPushButton("エラー内容をコピー")
            copy.setObjectName("copy_errors")
            copy.clicked.connect(lambda: self.copy_errors(copy, errors))
            buttons.addWidget(copy)
        buttons.addStretch()
        close = QPushButton("閉じる")
        close.setDefault(True)
        close.clicked.connect(self.accept)
        buttons.addWidget(close)
        layout.addLayout(buttons)

    def copy_errors(self, button, errors):
        QApplication.clipboard().setText(errors)
        button.setText("コピーしました")


class JobProgress(QDialog):
    def __init__(self, parent, directory, *, publish=False):
        super().__init__(parent)
        self.root = Path(directory)
        self.publish = publish
        self.title = "処理用データの作成・更新" if publish else "マスターの取り込み"
        self.setWindowTitle(self.title)
        self.setWindowModality(Qt.WindowModal)
        self.setMinimumWidth(440)
        self.started = datetime.now().astimezone()
        self.start = monotonic()
        self.results = []
        self.errors = []
        prefix = "data" if publish else "master"
        self.log_path = self.root / "logs" / f"{prefix}_{self.started:%Y%m%d_%H%M%S_%f}.txt"
        self.stream = None
        self.last_log = self.start
        self.cancelled = False
        self.current = ""
        self.last_update = 0
        self.phase = ""
        self.before = None
        layout = QVBoxLayout(self)
        self.label = QLabel()
        self.detail = QLabel()
        self.detail.setWordWrap(True)
        self.bar = QProgressBar()
        self.bar.setTextVisible(False)
        self.elapsed = QLabel()
        for widget in (self.label, self.detail, self.bar, self.elapsed):
            layout.addWidget(widget)
        self.detail.setTextFormat(Qt.PlainText)
        if publish:
            self.stop = QPushButton("中止")
            self.stop.setAutoDefault(False)
            self.stop.clicked.connect(self.reject)
            layout.addWidget(self.stop)
        else:
            self.setWindowFlag(Qt.WindowCloseButtonHint, False)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)

    def log(self, message):
        if self.stream is None:
            return
        try:
            self.stream.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}　{message}\n")
            self.stream.flush()
            self.last_log = monotonic()
        except (OSError, UnicodeError) as error:
            self.errors.append(f"ログの追記に失敗しました。{error}")
            self.close_log()

    def close_log(self):
        stream, self.stream = self.stream, None
        if stream is not None:
            try:
                stream.close()
            except OSError as error:
                self.errors.append(f"ログの保存に失敗しました。{error}")

    def start_log(self):
        try:
            self.log_path.parent.mkdir(exist_ok=True)
            self.stream = self.log_path.open("x", encoding="utf-8", errors="backslashreplace")
        except OSError as error:
            self.errors.append(f"ログを保存できませんでした。{error}")
            return
        self.log(f"{self.title} 開始　{self.root}")
        metadata = ConfigParser(interpolation=None, strict=False)
        try:
            metadata.read(Path(__file__).resolve().parents[1] / "metadata.txt", encoding="utf-8")
        except (ConfigError, UnicodeError):
            metadata.clear()
        version = metadata.get("general", "version", fallback="不明")
        self.log(f"{platform.system()} {platform.release()}　QGIS {Qgis.QGIS_VERSION}　HMG {version}")

    def reject(self):
        if self.publish:
            self.cancelled = True
            self.stop.setText("中止しています…")
            self.stop.setEnabled(False)

    def tick(self):
        self.elapsed.setText("経過時間　" + duration(monotonic() - self.start))

    def begin(self, label, index, total):
        self.current = f"{label}（{index}/{total}）"
        self.update_progress("準備中")

    def update_progress(self, phase="", done=0, total=0, detail=""):
        now = monotonic()
        changed = phase and (phase != self.phase or detail != self.detail.text())
        if not changed and now - self.last_update < 0.15 and not (total and done == total):
            return
        self.last_update = now
        if phase:
            self.phase = phase
            self.detail.setText(detail)
            self.detail.setVisible(bool(detail))
            self.bar.setRange(0, 100 if total > 0 else 0)
            count = ""
            if total > 0:
                percent = min(100, done * 100 // total)
                self.bar.setValue(percent)
                count = f"　{percent}%"
                if phase != "マスターへ書き込み":
                    count += f"（{done:,} / {total:,}）"
            self.label.setText(f"{self.current}　{phase}{count}")
        completed = total > 0 and done == total and phase != "マスターへ書き込み"
        if changed or completed or now - self.last_log >= 30:
            self.log(f"{self.label.text()}　{self.detail.text()}")
        self.tick()
        QApplication.processEvents()
        if self.cancelled and self.publish:
            raise InterruptedError("処理を中止しました。")

    @contextmanager
    def running(self):
        self.show()
        self.timer.start(1000)
        try:
            self.start_log()
            self.before = data_size(self.root, self.publish)
            with job_progress.observe(self.update_progress, self.log):
                yield self
        except InterruptedError as error:
            if not self.cancelled:
                self.errors.append(str(error))
        except Exception as error:
            self.errors.append(f"{self.current}　{self.phase}　{self.detail.text()}\n{error}")
        finally:
            self.timer.stop()
            self.hide()
        try:
            self.finish()
        finally:
            self.close_log()

    def finish(self):
        seconds = monotonic() - self.start
        lines = [f"所要時間　{duration(seconds)}（{seconds:,.2f}秒）"]
        try:
            after = data_size(self.root, self.publish)
            lines.append(f"保存先のデータ容量　{capacity(after)}（{after:,} バイト）")
            if self.before is not None:
                delta = after - self.before
                lines.append(f"今回の増減　{'+' if delta > 0 else ''}{capacity(delta)}")
        except (OSError, ValueError) as error:
            self.errors.append(f"容量を確認できませんでした。{error}")
        lines.extend(self.results)
        if self.cancelled:
            lines.append("確定済みのデータは保存されています。")
            if self.publish:
                lines.append("同じ保存先で再実行すると、確認済みの区画を再利用します。")
        status = "中止" if self.cancelled else "エラーあり" if self.errors else "完了"
        title = f"{self.title}（{status}）"
        self.log("\n".join([
            title, *lines, f"終了時の工程　{self.label.text()}　{self.detail.text()}",
            "", "エラー", *(self.errors or ["なし"]),
        ]))
        self.log("処理終了")
        if self.stream is not None:
            lines.append(f"\nログ　{self.log_path}")
        self.close_log()
        if self.errors and not self.cancelled:
            title = f"{self.title}（エラーあり）"
        dialog = JobResult(self.parent(), title, "\n".join(lines), "\n".join(self.errors))
        dialog.exec()
        dialog.deleteLater()
        self.deleteLater()
