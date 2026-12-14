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

    ids = range(1, GRID_SIZE ** 2 + 1)
    if set(cells) != set(ids):
        raise DetailImageError("IDが1〜49の7×7盤面を選んでください。")

    first = cells[1]
    west, north = first.xMinimum(), first.yMaximum()
    side = (cells[49].xMaximum() - west) / GRID_SIZE
    if side <= 0:
        raise DetailImageError("盤面のマスIDと座標の並びが一致しません。")
    normalized = {}
    for mesh_id in ids:
        row, col = divmod(mesh_id - 1, GRID_SIZE)
        expected = QgsRectangle(west + col * side, north - (row + 1) * side,
                                west + (col + 1) * side, north - row * side)
        actual = cells[mesh_id]
        if not all(math.isclose(a, b, abs_tol=GRID_TOLERANCE, rel_tol=0)
                   for a, b in zip(_bounds(actual), _bounds(expected))):
            raise DetailImageError(f"マス{mesh_id}の位置が7×7の盤面と一致しません。")
        normalized[mesh_id] = expected
    return normalized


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


def render_detail(layers, extent):
    settings = QgsMapSettings()
    settings.setLayers(layers)
    settings.setDestinationCrs(QgsCoordinateReferenceSystem(WEB_MERCATOR))
    settings.setTransformContext(QgsProject.instance().transformContext())
    settings.setBackgroundColor(QColor(255, 255, 255, 0))
    settings.setOutputSize(QSize(IMAGE_SIZE, IMAGE_SIZE))
    settings.setOutputDpi(IMAGE_DPI)
    settings.setExtent(extent)
    job = QgsMapRendererSequentialJob(settings)
    job.start()
    job.waitForFinished()
    errors = job.errors()
    if errors:
        raise DetailImageError("地図を描画できません。\n" + "\n".join(e.message for e in errors))
    image = job.renderedImage()
    if image.isNull() or not any(image.pixelColor(x, y).alpha()
                                 for x in range(IMAGE_SIZE // 16, IMAGE_SIZE, IMAGE_SIZE // 8)
                                 for y in range(IMAGE_SIZE // 16, IMAGE_SIZE, IMAGE_SIZE // 8)):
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
        for completed, (mesh_id, extent) in enumerate(board.items()):
            if not progress(completed):
                return None
            try:
                image = render_detail(layers, extent)
            except DetailImageError as error:
                raise DetailImageError(f"マス{mesh_id}: {error}") from error
            path = staging / f"tile_{mesh_id}.png"
            path.unlink(missing_ok=True)
            if not image.save(str(path), "PNG"):
                raise DetailImageError(f"{path.name}を保存できませんでした。")
        if not progress(len(board)):
            return None
        backup_folder = None
        if destination.exists():
            backup_folder = Path(mkdtemp(prefix=".detail-backup-", dir=parent))
            try:
                os.replace(destination, backup_folder / "detail")
            except OSError:
                backup_folder.rmdir()
                raise
        try:
            os.replace(staging, destination)
        except OSError:
            if backup_folder is not None:
                try:
                    os.replace(backup_folder / "detail", destination)
                    backup_folder.rmdir()
                except OSError as error:
                    raise DetailImageError(f"既存の画像は {backup_folder} に保存されています。") from error
            raise
        if backup_folder is not None:
            shutil.rmtree(backup_folder)
    return destination
