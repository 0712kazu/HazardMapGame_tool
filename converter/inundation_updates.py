"""Record affected inundation tiles with each successful master append."""

from contextlib import closing
from pathlib import Path
import sqlite3
from uuid import uuid4

from osgeo import osr
from qgis.core import QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsGeometry, QgsProject, QgsRectangle

from converter.job_progress import report
from converter.flood_area import AREA_TOLERANCE, _polygon_parts, tiles_for_extent
from converter.import_history import execute_sql


TABLE = "gpkgext_hmg_inundation_updates"


def tokyo_bay_extent(crs):
    # Exclude Tokyo's islands, using the same boundary for import and scoring.
    transform = QgsCoordinateTransform(
        QgsCoordinateReferenceSystem("EPSG:4326"), crs, QgsProject.instance(),
    )
    return transform.transformBoundingBox(QgsRectangle(139.0, 35.3, 140.0, 36.2))


def last_feature_id(dataset, name):
    layer = dataset.GetLayerByName(name)
    if layer is None:
        raise ValueError(f"浸水履歴レイヤーが見つかりません: {name}")
    fid = layer.GetFIDColumn().replace('"', '""')
    quoted_name = name.replace('"', '""')
    rows = execute_sql(dataset, f'SELECT MAX("{fid}") FROM "{quoted_name}"')
    try:
        return rows.GetNextFeature().GetField(0)
    finally:
        dataset.ReleaseResultSet(rows)


def record_inundation_updates(dataset, name, previous_fid=None, *, tokyo_surge=False):
    layer = dataset.GetLayerByName(name)
    source_crs = layer.GetSpatialRef().Clone()
    target_crs = osr.SpatialReference()
    target_crs.ImportFromEPSG(3857)
    for crs in (source_crs, target_crs):
        crs.SetAxisMappingStrategy(osr.OAMS_TRADITIONAL_GIS_ORDER)
    transform = osr.CoordinateTransformation(source_crs, target_crs)
    if previous_fid is not None:
        fid = layer.GetFIDColumn().replace('"', '""')
        layer.SetAttributeFilter(f'"{fid}" > {int(previous_fid)}')
    if tokyo_surge:
        code = layer.GetLayerDefn().GetFieldIndex("A49_002")
        if code < 0:
            raise ValueError("高潮の都道府県コード「A49_002」が見つかりません。")
        bay = tokyo_bay_extent(QgsCoordinateReferenceSystem("EPSG:3857"))
    affected = set()
    try:
        count = layer.GetFeatureCount()
        for index, feature in enumerate(layer):
            if index % 2000 == 0:
                report("更新区画を記録", index, count)
            if tokyo_surge and str(feature.GetField(code)).strip() != "13":
                continue
            source_geometry = feature.GetGeometryRef()
            if source_geometry is None or source_geometry.IsEmpty():
                continue
            projected = source_geometry.Clone()
            if projected.Transform(transform) != 0:
                raise ValueError("浸水ポリゴンを更新区画の座標系に変換できません。")
            geometry = QgsGeometry()
            geometry.fromWkb(bytes(projected.ExportToWkb()))
            if tokyo_surge and not bay.contains(geometry.boundingBox()):
                if not bay.intersects(geometry.boundingBox()):
                    continue
                geometry = geometry.intersection(QgsGeometry.fromRect(bay))
                if geometry.lastError():
                    raise ValueError(f"東京湾の高潮の範囲を切り分けられません: {geometry.lastError()}")
            for part in _polygon_parts(geometry):
                bounds = part.boundingBox()
                for tile, extent in tiles_for_extent(bounds):
                    if tile in affected:
                        continue
                    if extent.contains(bounds) and part.area() > AREA_TOLERANCE:
                        affected.add(tile)
                        continue
                    clipped = part.intersection(QgsGeometry.fromRect(extent))
                    if clipped.lastError():
                        raise ValueError(f"浸水ポリゴンの更新区画を特定できません: {clipped.lastError()}")
                    if clipped.area() > AREA_TOLERANCE:
                        affected.add(tile)
        report("更新区画を記録", count, count)
    finally:
        layer.SetAttributeFilter(None)
    layer = None
    if not affected:
        return

    execute_sql(dataset, f"""
        CREATE TABLE IF NOT EXISTS {TABLE} (
            col INTEGER NOT NULL, row INTEGER NOT NULL, generation TEXT NOT NULL,
            PRIMARY KEY (col, row)
        )
    """)
    generation = uuid4().hex
    for col, row in sorted(affected):
        execute_sql(dataset, f"INSERT OR REPLACE INTO {TABLE} VALUES ({col}, {row}, '{generation}')")


def inundation_updates(path):
    path = Path(path)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as database:
        if not database.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (TABLE,)).fetchone():
            return []
        return database.execute(f"SELECT col, row, generation FROM {TABLE} ORDER BY col, row").fetchall()
