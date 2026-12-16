"""Write Google Maps compatible WebP background tiles for the game."""
import math
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.PyQt.QtCore import QRectF, Qt
from qgis.PyQt.QtGui import QImage, QPainter
from qgis.core import QgsRectangle

from output.game_detail_images import (
    DetailImageError, publish_image_folders, render_background, save_webp, write_webp_format,
)


XYZ_ZOOM = 13
PREVIOUS_XYZ_FOLDERS = ("11", "12", "14")
XYZ_TILE_SIZE = 2048
WORLD_LIMIT = math.pi * 6378137.0


def xyz_frame(board):
    """Use the centered A1 landscape frame of the game's original export."""
    # Each outer row and column has a cell, even if a corner is absent.
    boxes = board.values()
    center_x = (min(b.xMinimum() for b in boxes) + max(b.xMaximum() for b in boxes)) / 2
    center_y = (min(b.yMinimum() for b in boxes) + max(b.yMaximum() for b in boxes)) / 2
    side = next(iter(boxes)).width()
    # Each board cell represents 60 mm on the 841 by 594 mm sheet.
    half_width = side * 841 / 120
    half_height = side * 594 / 120
    frame = QgsRectangle(center_x - half_width, center_y - half_height,
                         center_x + half_width, center_y + half_height)
    world = QgsRectangle(-WORLD_LIMIT, -WORLD_LIMIT, WORLD_LIMIT, WORLD_LIMIT)
    if not world.contains(frame):
        raise DetailImageError("盤面のA1横の範囲がWebメルカトルのタイル範囲を超えています。")
    return frame


def xyz_addresses(frame, zoom):
    span = 2 * WORLD_LIMIT / (1 << zoom)
    start_x = math.floor((frame.xMinimum() + WORLD_LIMIT) / span)
    stop_x = math.ceil((frame.xMaximum() + WORLD_LIMIT) / span)
    start_y = math.floor((WORLD_LIMIT - frame.yMaximum()) / span)
    stop_y = math.ceil((WORLD_LIMIT - frame.yMinimum()) / span)
    return [(x, y) for x in range(start_x, stop_x) for y in range(start_y, stop_y)]


def xyz_extent(zoom, x, y):
    span = 2 * WORLD_LIMIT / (1 << zoom)
    west = x * span - WORLD_LIMIT
    north = WORLD_LIMIT - y * span
    return QgsRectangle(west, north - span, west + span, north)


def _transparent_image(size):
    image = QImage(size, size, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    return image


def _render_tile(layers, extent, frame):
    size = XYZ_TILE_SIZE
    # Render at the standard map's z17 resolution before reducing the z13 tile.
    image = render_background(layers, extent, size * 2, allow_empty=True)
    image = image.scaled(size, size, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    covered = extent.intersect(frame)
    if not frame.contains(extent):
        pixels_per_meter = size / extent.width()
        pixels = QRectF((covered.xMinimum() - extent.xMinimum()) * pixels_per_meter,
                        (extent.yMaximum() - covered.yMaximum()) * pixels_per_meter,
                        covered.width() * pixels_per_meter, covered.height() * pixels_per_meter)
        clipped = _transparent_image(size)
        painter = QPainter(clipped)
        painter.setClipRect(pixels)
        painter.drawImage(0, 0, image)
        painter.end()
        image = clipped
    return image


def export_xyz_tiles(frame, layers, output_folder, progress):
    """Stage the complete level before replacing any previously generated tiles."""
    parent = Path(output_folder)
    addresses = xyz_addresses(frame, XYZ_ZOOM)
    total = len(addresses)
    has_background = False
    with TemporaryDirectory(dir=parent) as temp:
        staging = Path(temp) / str(XYZ_ZOOM)
        for completed, (x, y) in enumerate(addresses):
            if not progress(completed):
                return None
            path = staging / str(x) / f"{y}.webp"
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                image = _render_tile(layers, xyz_extent(XYZ_ZOOM, x, y), frame)
                if not has_background:
                    has_background = any(image.pixelColor(px, py).alpha()
                                         for px in range(0, XYZ_TILE_SIZE, 64)
                                         for py in range(0, XYZ_TILE_SIZE, 64))
                save_webp(image, path)
            except DetailImageError as error:
                raise DetailImageError(f"タイル {XYZ_ZOOM}/{x}/{y}.webp: {error}") from error
        if not has_background:
            raise DetailImageError("背景が描画されませんでした。地図の範囲または接続を確認してください。")
        if not progress(total):
            return None
        write_webp_format(staging)
        publish_image_folders({str(XYZ_ZOOM): staging}, parent, retire=PREVIOUS_XYZ_FOLDERS)
    return total
