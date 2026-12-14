"""Controls for creating the game's numbered map images."""
from pathlib import Path

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSpinBox,
    QWidget,
)
from qgis.core import QgsCsException
from qgis.gui import QgsFileWidget

from constants import HILLSHADE_OPACITY
from output.game_detail_images import (
    DetailImageError,
    export_detail_images,
    geotiff_background,
    load_board,
    qgis_background,
    render_detail,
)


class GameDetailTab(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.board_file = QgsFileWidget(self)
        self.board_file.setFilter("GeoJSON (*.json *.geojson)")
        self.use_geotiff = QCheckBox("GeoTIFFを使う", self)
        self.geotiff_file = QgsFileWidget(self)
        self.geotiff_file.setFilter("GeoTIFF (*.tif *.tiff)")
        self.opacity = QSpinBox(self)
        self.opacity.setRange(0, 100)
        self.opacity.setSuffix(" %")
        self.opacity.setValue(round(HILLSHADE_OPACITY * 100))
        self.preview_cell = QSpinBox(self)
        self.preview_cell.setRange(1, 49)
        self.preview_cell.setValue(25)
        self.preview_button = QPushButton("プレビューを表示", self)
        self.preview_button.clicked.connect(self.preview)
        self.preview_image = QLabel(self)
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.setMinimumHeight(160)
        self.preview_image.setText("盤面のGeoJSONを選択してください。")
        self.preview_image.setToolTip("プレビューは出力用の地図を縮小して表示します。")
        self.output_folder = QgsFileWidget(self)
        self.output_folder.setStorageMode(QgsFileWidget.GetDirectory)
        self.export_button = QPushButton("拡大画像49枚を出力", self)
        self.export_button.clicked.connect(self.export)

        layout = QFormLayout(self)
        layout.addRow("盤面のGeoJSON", self.board_file)
        layout.addRow("背景の指定", self.use_geotiff)
        layout.addRow("座標付き画像（EPSG:3857）", self.geotiff_file)
        layout.addRow("陰影の不透明度（乗算）", self.opacity)
        preview_controls = QHBoxLayout()
        preview_controls.addWidget(self.preview_cell)
        preview_controls.addWidget(self.preview_button)
        preview_controls.addStretch()
        layout.addRow("プレビューするマスID", preview_controls)
        layout.addRow(self.preview_image)
        attribution = QLabel('背景の出典：<a href="https://maps.gsi.go.jp/development/ichiran.html">国土地理院・地理院タイル</a>', self)
        attribution.setOpenExternalLinks(True)
        layout.addRow(attribution)
        layout.addRow("出力先フォルダー", self.output_folder)
        layout.addRow(self.export_button)

        self.use_geotiff.toggled.connect(self._update_source)
        self.board_file.fileChanged.connect(self._clear_preview)
        self.geotiff_file.fileChanged.connect(self._clear_preview)
        self.opacity.valueChanged.connect(self._clear_preview)
        self.preview_cell.valueChanged.connect(self._clear_preview)
        self._update_source(False)

    def _update_source(self, use_geotiff):
        self.geotiff_file.setEnabled(use_geotiff)
        self.opacity.setEnabled(not use_geotiff)
        self._clear_preview()

    def _clear_preview(self):
        self.preview_image.setText("プレビューを表示すると、選んだマスの地図を確認できます。")

    def _source(self):
        board = load_board(self.board_file.filePath())
        if self.use_geotiff.isChecked():
            layers = geotiff_background(self.geotiff_file.filePath(), board)
        else:
            layers = qgis_background(self.opacity.value() / 100)
        return board, layers

    def preview(self):
        try:
            board, layers = self._source()
            image = render_detail(layers, board[self.preview_cell.value()])
        except (DetailImageError, QgsCsException, OSError) as error:
            QMessageBox.warning(self, "拡大画像のプレビュー", str(error))
            return
        pixmap = QPixmap.fromImage(image).scaled(260, 260, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.preview_image.setPixmap(pixmap)

    def export(self):
        folder = self.output_folder.filePath()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(self, "拡大画像の出力", "保存先フォルダーを選んでください。")
            return
        progress = None
        try:
            board, layers = self._source()
            destination = Path(folder) / "detail"
            if any((destination / f"tile_{i}.png").exists() for i in board):
                answer = QMessageBox.question(
                    self, "拡大画像の上書き",
                    f"既存のマス画像を上書きしますか？\n{destination}",
                    QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
            progress = QProgressDialog("拡大画像を出力しています。", "キャンセル", 0, len(board), self)
            progress.setWindowModality(Qt.WindowModal)
            progress.setMinimumDuration(0)

            def advance(completed):
                progress.setValue(completed)
                return not progress.wasCanceled()

            saved = export_detail_images(board, layers, folder, advance)
        except (DetailImageError, QgsCsException, OSError) as error:
            if progress is not None:
                progress.hide()
            QMessageBox.warning(self, "拡大画像の出力", str(error))
            return
        finally:
            if progress is not None:
                progress.close()
        if saved is not None:
            QMessageBox.information(self, "拡大画像の出力", f"{len(board)}枚を保存しました。\n{saved}")
