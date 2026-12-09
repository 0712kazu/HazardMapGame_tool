"""Prepare non-overlapping A33 footprints on the shared 20 km grid."""

from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal, ogr
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsGeometry,
    QgsProject,
    QgsVectorLayer,
)

from converter import flood_area
from converter.vector_import import translate_to_gpkg
from hmg_utils import extract_sjis_zip, get_shapefiles_from_dir


HAZARD = "土砂災害警戒区域"
TILE_LAYER = "sediment_polygons"


def import_sediment_files(root_directory, output_path):
    """Retain the original polygons and attributes in a separate master."""
    root = Path(root_directory)
    destination = Path(output_path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as directory:
        temporary = Path(directory)
        sources = get_shapefiles_from_dir(str(root))
        for index, archive in enumerate(sorted(root.glob("*.zip"))):
            extracted = temporary / str(index)
            extracted.mkdir()
            extract_sjis_zip(str(archive), str(extracted))
            sources.extend(get_shapefiles_from_dir(str(extracted)))

        stage = temporary / destination.name
        for path in sorted(sources):
            source = gdal.OpenEx(path, gdal.OF_VECTOR, open_options=["ENCODING=CP932"])
            if source is None:
                raise ValueError(f"{HAZARD}の入力を開けません: {Path(path).name}")
            with source:
                geometry_type = ogr.GT_Flatten(source.GetLayer().GetGeomType())
                if geometry_type in (ogr.wkbPolygon, ogr.wkbMultiPolygon):
                    translate_to_gpkg(stage, source, destination.stem, HAZARD)

        if not stage.exists():
            raise ValueError(f"{HAZARD}のポリゴンが見つかりません。")
        if destination.exists():
            translate_to_gpkg(destination, str(stage), destination.stem, HAZARD)
        else:
            stage.replace(destination)


def _new_layer():
    return QgsVectorLayer("Polygon?crs=EPSG:3857&index=yes", TILE_LAYER, "memory")


def _append_parts(layer, geometries):
    features = []
    for geometry in geometries:
        if geometry.lastError():
            raise ValueError(f"{HAZARD}の形状を計算できませんでした: {geometry.lastError()}")
        for part in flood_area._polygon_parts(geometry):
            feature = QgsFeature(layer.fields())
            feature.setGeometry(part)
            features.append(feature)
    if features and not layer.dataProvider().addFeatures(features)[0]:
        raise ValueError(f"{HAZARD}の処理用レイヤーを作成できませんでした。")
    layer.updateExtents()


def _read_tile(path):
    layer = QgsVectorLayer(f"{path}|layername={TILE_LAYER}", TILE_LAYER, "ogr")
    return (layer,) if layer.isValid() else None


class SedimentTiles:
    def __init__(self, master):
        self.master = master
        self.revision = flood_area.history_revision(master)
        if self.revision is None:
            raise ValueError(f"{HAZARD}のGeoPackageを開けません。")
        _, source_path, _ = self.revision
        source = Path(source_path)
        self.directory = source.with_name(f"{source.stem}_tiles_v1")
        project = QgsProject.instance()
        web = QgsCoordinateReferenceSystem("EPSG:3857")
        self.to_web = QgsCoordinateTransform(master.crs(), web, project)
        self.to_source = QgsCoordinateTransform(web, master.crs(), project)

    def _build_tile(self, extent):
        request = QgsFeatureRequest().setFilterRect(self.to_source.transformBoundingBox(extent))
        request.setNoAttributes()
        candidates = []
        for feature in self.master.getFeatures(request):
            geometry = feature.geometry()
            # Match the previous scoring path's invalid-geometry filter.
            if geometry.isEmpty() or not geometry.isGeosValid():
                continue
            geometry.transform(self.to_web)
            candidates.append(geometry)

        layer = _new_layer()
        if candidates:
            # Dissolve first, then clip to the fixed tile. The stored footprints
            # share only their edges, so their areas can be added across tiles.
            dissolved = QgsGeometry.unaryUnion(candidates)
            if dissolved.lastError() or dissolved.isEmpty():
                raise ValueError(f"{HAZARD}を区画内で統合できませんでした: {dissolved.lastError()}")
            _append_parts(layer, [dissolved.intersection(QgsGeometry.fromRect(extent))])
        return (layer,)

    def _tile(self, key, extent):
        col, row = key
        return flood_area.load_or_build_tile(
            self.directory / f"{col}_{row}", self.master, extent, self.revision,
            self._build_tile, read_cache=_read_tile,
            write_cache=partial(flood_area.save_cache, hazard=HAZARD), hazard=HAZARD,
        )[0]

    def _check_revision(self):
        if flood_area.history_revision(self.master) != self.revision:
            raise ValueError(f"{HAZARD}の元データが更新されました。再計算してください。")

    def prepare(self, progress):
        tiles = {}
        for feature in self.master.getFeatures(QgsFeatureRequest().setNoAttributes()):
            geometry = feature.geometry()
            if not geometry.isEmpty():
                bounds = self.to_web.transformBoundingBox(geometry.boundingBox())
                tiles.update(flood_area.tiles_for_extent(bounds))

        progress(0, len(tiles))
        for completed, (key, extent) in enumerate(sorted(tiles.items()), start=1):
            self._tile(key, extent)
            progress(completed, len(tiles))
        self._check_revision()

    def mask_for_frame(self, frame_layer):
        bounds = frame_layer.extent()
        frame = QgsGeometry.unaryUnion([feature.geometry() for feature in frame_layer.getFeatures()])
        if frame.lastError():
            raise ValueError(f"計算範囲を読み取れませんでした: {frame.lastError()}")

        mask = _new_layer()
        for key, extent in flood_area.tiles_for_extent(bounds):
            tile = self._tile(key, extent)
            candidates = tile.getFeatures(QgsFeatureRequest().setFilterRect(bounds))
            _append_parts(mask, (feature.geometry().intersection(frame) for feature in candidates))
        self._check_revision()
        return mask
