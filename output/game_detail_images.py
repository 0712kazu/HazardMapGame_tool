"""Render the detail images referenced by the game's 7 by 7 board."""
import math
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp

from osgeo import gdal

from qgis.PyQt.QtCore import QSize
from qgis.PyQt.QtGui import QColor, QPainter
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsGeometry,
    QgsMapRendererSequentialJob,
    QgsMapSettings,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsRectangle,
    QgsVectorLayer,
)

from hmg_utils import create_xyz_basemap_layer


GRID_SIZE = 7
IMAGE_SIZE = 2084
IMAGE_DPI = 500
WEBP_QUALITY = 90
# A GeoJSON rounded to seven decimal places can vary by about a centimeter
# after conversion to Web Mercator. Allow for that round trip.
GRID_TOLERANCE = 0.05
WEB_MERCATOR = "EPSG:3857"


class DetailImageError(ValueError):
    pass


def load_board(geojson_path):
    path = Path(geojson_path)
    if not path.is_file() or path.suffix.lower() not in (".json", ".geojson"):
        raise DetailImageError("盤面のGeoJSON（.json または .geojson）を選んでください。")
    layer = QgsVectorLayer(str(path), "board", "ogr")
    if not layer.isValid() or not layer.crs().isValid() or "ID" not in layer.fields().names():
        raise DetailImageError("GeoJSONを読み込めません。盤面の座標とIDを確認してください。")

    crs = QgsCoordinateReferenceSystem(WEB_MERCATOR)
    transform = QgsCoordinateTransform(layer.crs(), crs, QgsProject.instance())
    cells = {}
    for feature in layer.getFeatures():
        value = feature["ID"]
        try:
            mesh_id = int(value)
            if mesh_id != float(value) or mesh_id in cells:
                raise ValueError
        except (ValueError, TypeError, OverflowError) as error:
            raise DetailImageError("マスIDは重複しない整数で指定してください。") from error
        geometry = feature.geometry()
        if geometry.isEmpty() or not geometry.isGeosValid():
            raise DetailImageError(f"マス{mesh_id}の形状が無効です。")
        geometry.transform(transform)
        box = geometry.boundingBox()
        if (geometry.type() != QgsGeometry.fromRect(box).type() or box.isEmpty()
                or abs(geometry.area() - box.area()) > box.perimeter() * GRID_TOLERANCE):
            raise DetailImageError(f"マス{mesh_id}がWebメルカトル上の四角形ではありません。")
        cells[mesh_id] = box

    return _position_cells(cells)


def _position_cells(cells):
    """Number playable cells west to east, starting in the northwest."""
    if not cells or len(cells) > GRID_SIZE ** 2:
        raise DetailImageError("7×7の盤面に収まるマスを選んでください。")
    west = min(box.xMinimum() for box in cells.values())
    east = max(box.xMaximum() for box in cells.values())
    north = max(box.yMaximum() for box in cells.values())
    south = min(box.yMinimum() for box in cells.values())
    side = (east - west) / GRID_SIZE
    if (not math.isfinite(side) or side <= GRID_TOLERANCE
            or not math.isclose(north - south, east - west, abs_tol=GRID_TOLERANCE, rel_tol=0)):
        raise DetailImageError("7×7の範囲を特定できません。外周の行・列とマスの大きさを確認してください。")
    board = {}
    for mesh_id, actual in cells.items():
        col = math.floor((actual.center().x() - west) / side)
        row = math.floor((north - actual.center().y()) / side)
        expected = QgsRectangle(west + col * side, north - (row + 1) * side,
                                west + (col + 1) * side, north - row * side)
        if not (0 <= row < GRID_SIZE and 0 <= col < GRID_SIZE and all(
                math.isclose(a, b, abs_tol=GRID_TOLERANCE, rel_tol=0)
                for a, b in zip(_bounds(actual), _bounds(expected)))):
            raise DetailImageError(f"マスID {mesh_id}の位置または大きさが7×7の盤面と一致しません。")
        position = row * GRID_SIZE + col + 1
        if position in board:
            raise DetailImageError(f"盤面の{position}番に複数のマスが重なっています。")
        board[position] = expected
    return dict(sorted(board.items()))


def _bounds(rectangle):
    return rectangle.xMinimum(), rectangle.yMinimum(), rectangle.xMaximum(), rectangle.yMaximum()


def qgis_background(opacity):
    host = "https://cyberjapandata.gsi.go.jp/xyz"
    standard = create_xyz_basemap_layer(f"{host}/std/{{z}}/{{x}}/{{y}}.png", "basemap_standard")
    if not standard.isValid():
        raise DetailImageError("標準地図を読み込めません。")
    if opacity == 0:
        return [standard]
    shade = create_xyz_basemap_layer(f"{host}/hillshademap/{{z}}/{{x}}/{{y}}.png", "basemap_hillshade")
    if not shade.isValid():
        raise DetailImageError("陰影図を読み込めません。")
    shade.setOpacity(opacity)
    shade.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
    return [shade, standard]


def geotiff_background(path, board):
    file = Path(path)
    if not file.is_file() or file.suffix.lower() not in (".tif", ".tiff"):
        raise DetailImageError("背景のGeoTIFF（.tif または .tiff）を選んでください。")
    try:
        dataset = gdal.Open(str(file), gdal.GA_ReadOnly)
    except RuntimeError as error:
        raise DetailImageError("GeoTIFFを開けません。") from error
    if dataset is None or dataset.GetDriver().ShortName != "GTiff":
        raise DetailImageError("GeoTIFFを開けません。")
    transform = dataset.GetGeoTransform(can_return_null=True)
    if transform is None or not dataset.GetProjection():
        raise DetailImageError("GeoTIFFに位置情報と座標系を設定してください。")
    layer = QgsRasterLayer(str(file), file.stem, "gdal")
    if not layer.isValid() or layer.crs() != QgsCoordinateReferenceSystem(WEB_MERCATOR):
        raise DetailImageError("GeoTIFFの座標系をEPSG:3857にしてください。")
    corners = [QgsPointXY(*gdal.ApplyGeoTransform(transform, x, y))
               for x, y in ((0, 0), (dataset.RasterXSize, 0),
                            (dataset.RasterXSize, dataset.RasterYSize), (0, dataset.RasterYSize), (0, 0))]
    footprint = QgsGeometry.fromPolygonXY([corners]).buffer(GRID_TOLERANCE, 4)
    uncovered = [str(i) for i, extent in board.items()
                 if not footprint.contains(QgsGeometry.fromRect(extent))]
    if uncovered:
        raise DetailImageError("GeoTIFFの範囲が盤面GeoJSONと一致しません。"
                               f"画像に収まらないマス: {', '.join(uncovered)}")
    return [layer]


def render_background(layers, extent, size=IMAGE_SIZE, *, allow_empty=False):
    settings = QgsMapSettings()
    settings.setLayers(layers)
    settings.setDestinationCrs(QgsCoordinateReferenceSystem(WEB_MERCATOR))
    settings.setTransformContext(QgsProject.instance().transformContext())
    settings.setBackgroundColor(QColor(255, 255, 255, 0))
    settings.setOutputSize(QSize(size, size))
    settings.setOutputDpi(IMAGE_DPI)
    settings.setExtent(extent)
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    errors = job.errors()
    if errors:
        raise DetailImageError("地図を描画できません。\n" + "\n".join(e.message for e in errors))
    image = job.renderedImage()
    if image.isNull() or (not allow_empty and not any(
        image.pixelColor(x, y).alpha()
        for x in range(size // 16, size, size // 8)
        for y in range(size // 16, size, size // 8)
    )):
        raise DetailImageError("背景が描画されませんでした。地図の範囲または接続を確認してください。")
    return image


def export_detail_images(board, layers, output_folder, progress):
    """Publish the complete batch only after every image has been rendered."""
    parent = Path(output_folder)
    destination = parent / "detail"
    if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
        raise DetailImageError("出力先のdetailをフォルダーとして使用できません。")
    with TemporaryDirectory(dir=parent) as temp:
        staging = Path(temp) / "new"
        if destination.exists():
            shutil.copytree(destination, staging, symlinks=True)
        else:
            staging.mkdir()
        # Remove stale numbered images only in the staged copy, including newly absent cells.
        for position in range(1, GRID_SIZE ** 2 + 1):
            for suffix in ("png", "webp"):
                (staging / f"tile_{position}.{suffix}").unlink(missing_ok=True)
        for completed, (position, extent) in enumerate(board.items()):
            if not progress(completed):
                return None
            try:
                image = render_background(layers, extent)
            except DetailImageError as error:
                raise DetailImageError(f"マス{position}: {error}") from error
            save_webp(image, staging / f"tile_{position}.webp")
        if not progress(len(board)):
            return None
        write_webp_format(staging)
        publish_image_folders({"detail": staging}, parent)
    return destination


def save_webp(image, path):
    path.unlink(missing_ok=True)
    if not image.save(str(path), "WEBP", WEBP_QUALITY):
        raise DetailImageError(f"{path.name}をWebPで保存できませんでした。")


def write_webp_format(folder):
    path = folder / "format.json"
    path.unlink(missing_ok=True)
    path.write_text('{"format":"webp"}\n', encoding="utf-8")


def publish_image_folders(staged, parent, *, retire=()):
    """Replace generated folders and optionally remove previous output levels."""
    for name in (*staged, *retire):
        destination = parent / name
        if destination.is_symlink() or (destination.exists() and not destination.is_dir()):
            raise DetailImageError(f"出力先の{name}をフォルダーとして使用できません。")

    backup = Path(mkdtemp(prefix=".map-images-backup-", dir=parent))
    published = []
    try:
        for name in (*staged, *retire):
            destination = parent / name
            if destination.exists():
                os.replace(destination, backup / name)
        for name, source in staged.items():
            os.replace(source, parent / name)
            published.append(name)
    except OSError:
        try:
            for name in reversed(published):
                os.replace(parent / name, staged[name])
            for path in backup.iterdir():
                os.replace(path, parent / path.name)
            backup.rmdir()
        except OSError as error:
            raise DetailImageError(f"既存の画像は {backup} に保存されています。") from error
        raise
    shutil.rmtree(backup)
