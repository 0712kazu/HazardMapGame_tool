"""Controls for exporting the game's background and numbered map images."""
from pathlib import Path

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QPixmap
from qgis.PyQt.QtWidgets import (
    QCheckBox,
    QComboBox,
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
    GRID_SIZE,
    DetailImageError,
    export_detail_images,
    geotiff_background,
    load_board,
    qgis_background,
    render_background,
)
from output.game_xyz_tiles import (
    PREVIOUS_XYZ_FOLDERS, XYZ_ZOOM, export_xyz_tiles, xyz_addresses, xyz_frame,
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
        self.preview_cell = QComboBox(self)
        self.preview_button = QPushButton("プレビューを表示", self)
        self.preview_button.clicked.connect(self.preview)
        self.preview_image = QLabel(self)
        self.preview_image.setAlignment(Qt.AlignCenter)
        self.preview_image.setMinimumHeight(160)
        self.preview_image.setText("盤面のGeoJSONを選択してください。")
        self.preview_image.setToolTip("プレビューは出力用の地図を縮小して表示します。")
        self.output_folder = QgsFileWidget(self)
        self.output_folder.setStorageMode(QgsFileWidget.GetDirectory)
        self.export_button = QPushButton("拡大画像をWebP出力", self)
        self.export_button.clicked.connect(self.export)
        self.xyz_button = QPushButton(f"背景タイルをWebP出力（ズーム{XYZ_ZOOM}）", self)
        self.xyz_button.clicked.connect(lambda: self.export(xyz=True))

        layout = QFormLayout(self)
        layout.addRow("盤面のGeoJSON", self.board_file)
        layout.addRow("背景の指定", self.use_geotiff)
        layout.addRow("座標付き画像（EPSG:3857）", self.geotiff_file)
        layout.addRow("陰影の不透明度（乗算）", self.opacity)
        preview_controls = QHBoxLayout()
        preview_controls.addWidget(self.preview_cell)
        preview_controls.addWidget(self.preview_button)
        preview_controls.addStretch()
        layout.addRow("画像番号（左上から右へ）", preview_controls)
        layout.addRow(self.preview_image)
        attribution = QLabel('背景の出典：<a href="https://maps.gsi.go.jp/development/ichiran.html">国土地理院・地理院タイル</a>', self)
        attribution.setOpenExternalLinks(True)
        layout.addRow(attribution)
        layout.addRow("出力先フォルダー", self.output_folder)
        export_actions = QHBoxLayout()
        export_actions.addWidget(self.export_button)
        export_actions.addWidget(self.xyz_button)
        export_actions.addStretch()
        layout.addRow(export_actions)

        self.use_geotiff.toggled.connect(self._update_source)
        self.board_file.fileChanged.connect(self._update_board)
        self.geotiff_file.fileChanged.connect(self._clear_preview)
        self.opacity.valueChanged.connect(self._clear_preview)
        self.preview_cell.currentIndexChanged.connect(self._clear_preview)
        self._update_source(False)

    def _update_board(self, path):
        self.preview_cell.clear()
        self.export_button.setText("拡大画像をWebP出力")
        try:
            board = load_board(path)
        except (DetailImageError, QgsCsException, OSError) as error:
            self.preview_image.setText(str(error))
            return
        for position in board:
            self.preview_cell.addItem(str(position), position)
        self.preview_cell.setCurrentIndex(self.preview_cell.findData(25) if 25 in board else 0)
        self.export_button.setText(f"拡大画像{len(board)}枚をWebP出力")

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
            position = self.preview_cell.currentData()
            if position not in board:
                raise DetailImageError("盤面のGeoJSONを選び直してください。")
            image = render_background(layers, board[position])
        except (DetailImageError, QgsCsException, OSError) as error:
            QMessageBox.warning(self, "拡大画像のプレビュー", str(error))
            return
        pixmap = QPixmap.fromImage(image).scaled(260, 260, Qt.KeepAspectRatio, Qt.SmoothTransformation)
        self.preview_image.setPixmap(pixmap)

    def export(self, *, xyz=False):
        folder = self.output_folder.filePath()
        title = "背景XYZタイルの出力" if xyz else "拡大画像の出力"
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(self, title, "保存先フォルダーを選んでください。")
            return
        progress = None
        try:
            board, layers = self._source()
            root = Path(folder)
            if xyz:
                frame = xyz_frame(board)
                total = len(xyz_addresses(frame, XYZ_ZOOM))
                overwrite = any((root / name).exists() for name in (*PREVIOUS_XYZ_FOLDERS, str(XYZ_ZOOM)))
                prompt = f"既存のズーム11〜14のフォルダーを、ズーム{XYZ_ZOOM}のWebPタイルに入れ替えますか？\n{root}"
                destination = root
            else:
                total = len(board)
                destination = root / "detail"
                overwrite = any((destination / f"tile_{i}.{suffix}").exists()
                                for i in range(1, GRID_SIZE ** 2 + 1) for suffix in ("png", "webp"))
                prompt = f"既存の1〜49番の画像を今回の{total}枚に入れ替えますか？欠番の古い画像も削除します。\n{destination}"
            if overwrite and QMessageBox.question(
                self, "画像の上書き", prompt,
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            ) != QMessageBox.Yes:
                return
            progress = QProgressDialog(f"{title}を実行しています。", "キャンセル", 0, total, self)
            progress.setWindowModality(Qt.WindowModal)
            progress.setMinimumDuration(0)
            # Explicitly close it after the staged files are published.
            progress.setAutoReset(False)

            def advance(completed):
                progress.setValue(completed)
                return not progress.wasCanceled()

            if xyz:
                saved = export_xyz_tiles(frame, layers, folder, advance)
            else:
                saved = export_detail_images(board, layers, folder, advance)
        except (DetailImageError, QgsCsException, OSError) as error:
            if progress is not None:
                progress.hide()
            QMessageBox.warning(self, title, str(error))
            return
        finally:
            if progress is not None:
                progress.close()
        if saved is not None:
            QMessageBox.information(self, title, f"{total}枚を保存しました。\n{destination}")
