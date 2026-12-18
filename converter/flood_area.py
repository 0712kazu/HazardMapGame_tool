"""Build and distribute cached 20 m flood volumes over actual flooded footprints."""

from base64 import b32encode
from collections import defaultdict
from hashlib import sha256
import json
from math import ceil, floor, fsum
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from converter.job_progress import report

from qgis.core import (
    NULL,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProject,
    QgsProviderRegistry,
    QgsRectangle,
    QgsSpatialIndex,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)

CELL_SIZE = 20
CELL_AREA = CELL_SIZE**2
CACHE_REGION_STEP = 2000
CACHE_TILE_SIZE = 20_000
CACHE_VERSION = "3"
# Ignore numerical slivers at shared boundaries. Units are projected square metres.
AREA_TOLERANCE = 1e-8


def aligned_extent(rect):
    step = CACHE_REGION_STEP
    return QgsRectangle(
        floor(rect.xMinimum() / step) * step,
        floor(rect.yMinimum() / step) * step,
        ceil(rect.xMaximum() / step) * step,
        ceil(rect.yMaximum() / step) * step,
    )


def tiles_for_extent(rect):
    """Yield the fixed EPSG:3857 tiles that intersect the requested area."""
    step = CACHE_TILE_SIZE
    for col in range(floor(rect.xMinimum() / step), ceil(rect.xMaximum() / step)):
        for row in range(floor(rect.yMinimum() / step), ceil(rect.yMaximum() / step)):
            yield (col, row), tile_extent(col, row)


def tile_extent(col, row):
    step = CACHE_TILE_SIZE
    return QgsRectangle(col * step, row * step, (col + 1) * step, (row + 1) * step)


def history_revision(layer):
    details = QgsProviderRegistry.instance().decodeUri(layer.providerType(), layer.source())
    if not details.get("path"):
        return None
    path = Path(details["path"]).resolve()
    if not path.is_file():
        return None
    revisions = []
    for file in (path, path.with_name(path.name + "-wal")):
        try:
            stat = file.stat()
            revisions.append((stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
        except FileNotFoundError:
            revisions.append(None)
    return layer.source(), str(path), tuple(revisions)


def _tile_signature(history, extent, *, previous_signature=None):
    """Detect changes to the source features that can contribute to this tile."""
    project = QgsProject.instance()
    tile_crs = QgsCoordinateReferenceSystem("EPSG:3857")
    source_extent = QgsCoordinateTransform(tile_crs, history.crs(), project).transformBoundingBox(extent)
    to_tile = QgsCoordinateTransform(history.crs(), tile_crs, project)
    frame = QgsGeometry.fromRect(extent)
    request = QgsFeatureRequest().setFilterRect(source_extent)
    request.setFlags(QgsFeatureRequest.ExactIntersect)
    signatures = []
    previous_rows = []
    for feature in history.getFeatures(request):
        geometry = feature.geometry()
        if not source_extent.contains(geometry.boundingBox()):
            projected = QgsGeometry(geometry)
            projected.transform(to_tile)
            clipped = projected.intersection(frame)
            if not clipped.lastError():
                if clipped.area() <= AREA_TOLERANCE:
                    continue
                geometry = clipped
        attributes = tuple(None if value == NULL else str(value) for value in feature.attributes())
        wkb = bytes(geometry.asWkb())
        if previous_signature is None:
            signatures.append(_feature_signature(attributes, wkb))
        else:
            previous_rows.append((attributes, wkb))
    fields = tuple((field.name(), field.typeName()) for field in history.fields())
    crs = history.crs().toWkt()
    if previous_signature is None:
        return _signature(crs, fields, signatures)

    # Appending a delivery can add columns to the master. If those columns
    # are all NULL here, a cache from the earlier schema is still valid.
    minimum = max(
        (index + 1 for attributes, _ in previous_rows
         for index, value in enumerate(attributes) if value is not None), default=0,
    )
    for count in range(len(fields) - 1, minimum - 1, -1):
        signatures = [_feature_signature(attributes[:count], wkb) for attributes, wkb in previous_rows]
        if _signature(crs, fields[:count], signatures) == previous_signature:
            return count
    return None


def _feature_signature(attributes, wkb):
    digest = sha256(repr(attributes).encode())
    digest.update(wkb)
    return digest.digest()


def _signature(crs, fields, signatures):
    digest = sha256(repr((CACHE_VERSION, crs, fields)).encode())
    for signature in sorted(signatures):
        digest.update(signature)
    return digest.hexdigest()


def _cache_path(directory, signature):
    # Lowercase Base32 preserves all 256 bits on case-insensitive filesystems.
    token = b32encode(bytes.fromhex(signature)).decode("ascii").rstrip("=").lower()
    compact = directory / f"v-{token}.gpkg"
    legacy = directory / f"{signature}.gpkg"
    return legacy if not compact.exists() and legacy.is_file() else compact


def load_or_build_tile(
    directory, history, extent, revision, build, *, read_cache=None, write_cache=None,
    hazard="浸水", reuse_appended_fields=False,
):
    """Reuse the tile after unrelated source edits, or build it from its full history."""
    read_cache = read_cache or cached_layers
    write_cache = write_cache or save_cache
    revision_key = sha256(repr((CACHE_VERSION, extent.toString(), revision)).encode()).hexdigest()
    state_path = directory / "current.json"
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    previous_signature = state.get("signature")
    previous_path = None
    if isinstance(previous_signature, str) and re.fullmatch(r"[0-9a-f]{64}", previous_signature):
        previous_path = _cache_path(directory, previous_signature)
        if (state.get("revision") == revision_key and previous_path.is_file()
                and (cached := read_cache(previous_path)) is not None):
            return cached

    signature = _tile_signature(history, extent)
    path = _cache_path(directory, signature)
    cached = read_cache(path) if path.is_file() else None
    field_count = len(history.fields())
    previous_count = state.get("field_count")
    if (cached is None and reuse_appended_fields and previous_path is not None
            and previous_path.is_file()
            and (not isinstance(previous_count, int) or previous_count < field_count)):
        compatible_count = _tile_signature(history, extent, previous_signature=previous_signature)
        if compatible_count is not None and (cached := read_cache(previous_path)) is not None:
            signature, field_count = previous_signature, compatible_count
    if cached is None:
        layers = build(extent)
        if history_revision(history) != revision:
            raise ValueError(f"{hazard}の元データが区画の作成中に更新されました。再計算してください。")
        try:
            write_cache(path, *layers)
        except PermissionError:
            # Another reader on Windows can already have this identical tile open.
            if read_cache(path) is None:
                raise
        cached = read_cache(path)
        if cached is None:
            raise ValueError(f"保存した{hazard}の処理用区画を読み込めませんでした。")

    if history_revision(history) != revision:
        raise ValueError(f"{hazard}の元データが区画の作成中に更新されました。再計算してください。")
    with TemporaryDirectory(dir=directory) as temporary:
        staged = Path(temporary) / state_path.name
        staged.write_text(json.dumps({
            "revision": revision_key, "signature": signature, "field_count": field_count,
        }), encoding="utf-8")
        staged.replace(state_path)
    return cached


def _polygon_parts(geometry):
    if geometry.isNull() or geometry.isEmpty():
        return
    if QgsWkbTypes.geometryType(geometry.wkbType()) == QgsWkbTypes.PolygonGeometry:
        if not geometry.isMultipart():
            yield geometry
            return
    for part in geometry.asGeometryCollection():
        if part.wkbType() != geometry.wkbType() or part.isMultipart():
            yield from _polygon_parts(part)


def _checked(geometry):
    if geometry.lastError():
        raise ValueError(f"洪水の浸水面積を計算できませんでした: {geometry.lastError()}")
    return geometry


def _make_feature(layer, geometry, attributes):
    feature = QgsFeature(layer.fields())
    feature.setGeometry(geometry)
    feature.setAttributes(attributes)
    return feature


def maximum_depth_areas(depth_layer, extent=None):
    """Assign each location the greatest positive depth across all records."""
    groups = defaultdict(list)
    frame = QgsGeometry.fromRect(extent) if extent is not None else None
    for feature in depth_layer.getFeatures():
        depth = feature["depth"]
        if depth == NULL or depth <= 0:
            continue
        geometry = feature.geometry()
        if frame is not None and not extent.contains(geometry.boundingBox()):
            geometry = _checked(geometry.intersection(frame))
        if not geometry.isEmpty():
            groups[float(depth)].append(geometry)

    output = QgsVectorLayer("Polygon?crs=EPSG:3857&field=depth:double", "flood_depth", "memory")
    covered = QgsGeometry()
    for depth, geometries in sorted(groups.items(), reverse=True):
        union = _checked(QgsGeometry.unaryUnion(geometries))
        exclusive = union if covered.isNull() else _checked(union.difference(covered))
        features = [_make_feature(output, geom, [depth]) for geom in _polygon_parts(exclusive)]
        if features and not output.dataProvider().addFeatures(features)[0]:
            raise ValueError("浸水深レイヤーを作成できませんでした。")
        covered = union if covered.isNull() else _checked(covered.combine(union))
    output.updateExtents()
    return output


def _grid_range(lower, upper):
    return range(floor(lower / CELL_SIZE), ceil(upper / CELL_SIZE))


def volume_cells(depth_areas, extent):
    """Store only wet cells, with a real flooded geometry and depth × area."""
    source = {feature.id(): feature for feature in depth_areas.getFeatures()}
    index = QgsSpatialIndex()
    index.addFeatures(list(source.values()))
    cells = QgsVectorLayer(
        "MultiPolygon?crs=EPSG:3857&field=cell_x:integer&field=cell_y:integer"
        "&field=wet_area:double&field=volume:double",
        "flood_cells",
        "memory",
    )
    block_size = 16 * CELL_SIZE
    for x in range(int(extent.xMinimum()), int(extent.xMaximum()), block_size):
        for y in range(int(extent.yMinimum()), int(extent.yMaximum()), block_size):
            report()
            rect = QgsRectangle(x, y, min(x + block_size, extent.xMaximum()),
                                min(y + block_size, extent.yMaximum()))
            block = QgsGeometry.fromRect(rect)
            parts = defaultdict(list)
            for fid in index.intersects(rect):
                depth = source[fid]["depth"]
                geometry = source[fid].geometry()
                clipped = geometry if rect.contains(geometry.boundingBox()) else _checked(geometry.intersection(block))
                for part in _polygon_parts(clipped):
                    bounds = part.boundingBox()
                    for col in _grid_range(bounds.xMinimum(), bounds.xMaximum()):
                        for row in _grid_range(bounds.yMinimum(), bounds.yMaximum()):
                            cell_rect = QgsRectangle(col * CELL_SIZE, row * CELL_SIZE,
                                                     (col + 1) * CELL_SIZE, (row + 1) * CELL_SIZE)
                            cut = part if cell_rect.contains(bounds) else _checked(
                                part.intersection(QgsGeometry.fromRect(cell_rect))
                            )
                            for wet in _polygon_parts(cut):
                                area = wet.area()
                                if area > AREA_TOLERANCE:
                                    parts[col, row].append((wet, area, area * depth))

            features = []
            for (col, row), cell_parts in parts.items():
                geometries, areas, volumes = zip(*cell_parts)
                footprint = geometries[0] if len(geometries) == 1 else _checked(
                    QgsGeometry.unaryUnion(geometries)
                )
                footprint.convertToMultiType()
                features.append(_make_feature(cells, footprint, [col, row, fsum(areas), fsum(volumes)]))
            if features and not cells.dataProvider().addFeatures(features)[0]:
                raise ValueError("洪水の20m処理用データを作成できませんでした。")
    cells.updateExtents()
    cells.dataProvider().createSpatialIndex()
    return cells


def apportioned_depths(cells, mesh):
    return apportioned_tile_depths(((cells.extent(), cells),), mesh)


def apportioned_tile_depths(tiles, mesh):
    """Divide the volume by a 20 m cell area after allocating its wet fraction."""
    tiles = tuple(tiles)
    depths = {}
    for feature in mesh.getFeatures():
        geometry = feature.geometry()
        bounds = geometry.boundingBox()
        engine = QgsGeometry.createGeometryEngine(geometry.constGet())
        engine.prepareGeometry()
        contributions = []
        for extent, cells in tiles:
            if not extent.intersects(bounds):
                continue
            for cell in cells.getFeatures(QgsFeatureRequest().setFilterRect(bounds)):
                wet = cell.geometry()
                if engine.contains(wet.constGet()):
                    contributions.append(cell["volume"])
                elif engine.intersects(wet.constGet()):
                    area = _checked(geometry.intersection(wet)).area()
                    if area > AREA_TOLERANCE:
                        contributions.append(cell["volume"] * min(1.0, area / cell["wet_area"]))
        depths[feature.id()] = fsum(contributions) / CELL_AREA
    return depths


def cached_layers(path):
    cells = QgsVectorLayer(f"{path}|layername=flood_cells", "flood_cells", "ogr")
    depths = QgsVectorLayer(f"{path}|layername=flood_depth", "flood_depth", "ogr")
    if cells.isValid() and depths.isValid():
        return cells, depths
    return None


def save_cache(path, *layers, hazard="洪水"):
    """Publish all layers together, so incomplete cache files are never reused."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="t", dir=path.parent) as temporary:
        # GDAL appends auxiliary SQLite filenames while building its R-tree.
        staged = Path(temporary) / "c.gpkg"
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        for layer in layers:
            options.layerName = layer.name()
            error = QgsVectorFileWriter.writeAsVectorFormatV3(
                layer, str(staged), QgsProject.instance().transformContext(), options
            )
            if error[0] != QgsVectorFileWriter.NoError:
                raise ValueError(f"{hazard}の処理用データを保存できませんでした: {error[1]}")
            options.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
        staged.replace(path)
