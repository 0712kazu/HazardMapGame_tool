"""Build and distribute cached 20 m flood volumes over actual flooded footprints."""

from collections import defaultdict
from math import ceil, floor, fsum
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.core import (
    NULL,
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
CACHE_VERSION = "1"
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


def maximum_depth_areas(depth_layer, edition_field=None):
    """Assign each location to the newest edition, then its greatest depth."""
    groups = defaultdict(list)
    for feature in depth_layer.getFeatures():
        depth = feature["depth"]
        if depth == NULL or (depth <= 0 and edition_field is None):
            continue
        # Existing tsunami GeoPackages can lack edition metadata. Those rows
        # contribute only where a dated edition does not already cover them.
        edition = feature[edition_field] if edition_field else NULL
        groups[(0 if edition == NULL else int(edition), float(depth))].append(feature.geometry())

    uri = "Polygon?crs=EPSG:3857&field=depth:double"
    if edition_field is not None:
        uri += f"&field={edition_field}:integer"
    output = QgsVectorLayer(uri, "flood_depth", "memory")
    covered = QgsGeometry()
    for (edition, depth), geometries in sorted(groups.items(), reverse=True):
        union = _checked(QgsGeometry.unaryUnion(geometries))
        exclusive = union if covered.isNull() else _checked(union.difference(covered))
        if depth > 0:
            attributes = [depth]
            if edition_field is not None:
                attributes.append(edition or NULL)
            features = [_make_feature(output, geom, attributes) for geom in _polygon_parts(exclusive)]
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
    """Divide the volume by a 20 m cell area after allocating its wet fraction."""
    depths = {}
    for feature in mesh.getFeatures():
        geometry = feature.geometry()
        bounds = geometry.boundingBox()
        engine = QgsGeometry.createGeometryEngine(geometry.constGet())
        engine.prepareGeometry()
        contributions = []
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


def save_cache(path, cells, depths):
    """Publish both layers together, so incomplete cache files are never reused."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as temporary:
        staged = Path(temporary) / path.name
        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = "GPKG"
        for layer in (cells, depths):
            options.layerName = layer.name()
            error = QgsVectorFileWriter.writeAsVectorFormatV3(
                layer, str(staged), QgsProject.instance().transformContext(), options
            )
            if error[0] != QgsVectorFileWriter.NoError:
                raise ValueError(f"洪水の処理用データを保存できませんでした: {error[1]}")
            options.actionOnExistingFile = QgsVectorFileWriter.CreateOrOverwriteLayer
        staged.replace(path)
