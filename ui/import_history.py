"""Review seamless-data provenance and export the recorded import history."""

from datetime import datetime

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QDialog, QDialogButtonBox, QFileDialog, QHeaderView,
    QLabel, QMessageBox, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from converter.import_history import CSV_COLUMNS, import_history, write_history_csv


def _table(columns, rows):
    table = QTableWidget(len(rows), len(columns))
    table.setHorizontalHeaderLabels(columns)
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().hide()
    for row_index, row in enumerate(rows):
        for column, value in enumerate(row):
            table.setItem(row_index, column, QTableWidgetItem("" if value is None else str(value)))
    return table


def review_import_sources(parent, hazard, sources):
    dialog = QDialog(parent)
    dialog.setWindowTitle(f"取り込み内容の確認 · {hazard}")
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel("配布元・対象地域・公表年度を必要に応じて修正できます。年度の空欄は不明として保存します。"))
    sources = sorted(sources, key=lambda row: not bool(row.warning))
    warnings = sum(bool(row.warning) for row in sources)
    if warnings:
        layout.addWidget(QLabel(f"年度の相違 {warnings}件（先頭に表示）。修正後も該当ZIPは移動しません。"))
    table = _table(
        ("元ファイル名", "配布元", "対象地域", "公表年度", "種類・確認事項"),
        [(source.filename, source.provider, source.region, source.year,
          source.hazard + " " + source.warning) for source in sources],
    )
    for row in range(table.rowCount()):
        table.item(row, 4).setFlags(table.item(row, 4).flags() & ~Qt.ItemIsEditable)
        table.item(row, 0).setFlags(table.item(row, 0).flags() & ~Qt.ItemIsEditable)
    layout.addWidget(table)
    buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
    buttons.button(QDialogButtonBox.Ok).setText("取り込む")
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    def accept():
        changes = []
        for row in range(table.rowCount()):
            provider, region, year = (table.item(row, col).text().strip() for col in (1, 2, 3))
            if year in ("", "不明"):
                year = None
            elif year.isdecimal() and len(year) == 4 and int(year) >= 1900:
                year = int(year)
            else:
                QMessageBox.warning(dialog, "公表年度の確認", "公表年度は西暦4桁か空欄で入力してください。")
                table.setCurrentCell(row, 3)
                return
            if sources[row].warning and year is None:
                QMessageBox.warning(dialog, "年度の相違", "ZIPと内部ファイルの年度を確認して入力してください。")
                table.setCurrentCell(row, 3)
                return
            changes.append((provider, region, year))
        for source, (provider, region, year) in zip(sources, changes):
            source.provider, source.region, source.year = provider, region, year
        dialog.accept()

    buttons.accepted.connect(accept)
    dialog.resize(850, 410)
    return dialog.exec() == QDialog.Accepted


def show_import_history(parent, directory):
    history = import_history(directory)
    rows = [
        (hazard, provider or "不明", region or "不明", year if year is not None else "不明",
         filename, datetime.fromisoformat(imported_at).astimezone().isoformat(timespec="seconds"),
         source_id, master)
        for hazard, provider, region, year, filename, imported_at, source_id, master in history
    ]
    dialog = QDialog(parent)
    dialog.setWindowTitle("取り込み履歴")
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel(f"{len(rows)}件の取り込み記録があります。履歴IDはマスターごとに採番します。旧データで対応が不明な場合は空欄です。"))
    table = _table(CSV_COLUMNS, rows)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    layout.addWidget(table)
    buttons = QDialogButtonBox(QDialogButtonBox.Close)
    export = buttons.addButton("CSVで保存", QDialogButtonBox.ActionRole)
    export.setEnabled(bool(rows))
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    def save():
        path, _ = QFileDialog.getSaveFileName(
            dialog, "取り込み履歴を保存", "取り込み履歴.csv", "CSV (*.csv)"
        )
        if path:
            if not path.lower().endswith(".csv"):
                path += ".csv"
            try:
                write_history_csv(path, rows)
            except OSError as error:
                QMessageBox.warning(dialog, "CSVの保存エラー", str(error))

    export.clicked.connect(save)
    dialog.resize(920, 460)
    dialog.exec()
