"""Cache dissolved polygon footprints on the common 20 km grid."""

from functools import partial
from pathlib import Path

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
from converter.job_progress import report
from converter.cache_location import selected_folder, tile_directory


class PolygonTiles:
    def __init__(self, master, *, hazard, layer_name, expression=None):
        self.hazard = hazard
        self.layer_name = layer_name
        self.expression = expression
        self.master = master
        self.revision = flood_area.history_revision(master)
        if self.revision is None or not master.isValid() or not master.crs().isValid():
            raise ValueError(f"{self.hazard}のGeoPackageを開けません。")
        project = QgsProject.instance()
        web = QgsCoordinateReferenceSystem("EPSG:3857")
        self.to_web = QgsCoordinateTransform(master.crs(), web, project)
        self.to_source = QgsCoordinateTransform(web, master.crs(), project)

    @property
    def directory(self):
        _, source_path, _ = self.revision
        source = Path(source_path)
        # Keep using existing local land-use and sediment tiles when no override is set.
        legacy = source.with_name(f"{source.stem}_tiles_v1")
        return (
            legacy if not selected_folder() and legacy.is_dir()
            else tile_directory(source, self.layer_name, "v1")
        )

    def _new_layer(self):
        return QgsVectorLayer("Polygon?crs=EPSG:3857&index=yes", self.layer_name, "memory")

    def _append_parts(self, layer, geometries):
        features = []
        for geometry in geometries:
            if geometry.lastError():
                raise ValueError(f"{self.hazard}の形状を計算できませんでした: {geometry.lastError()}")
            for part in flood_area._polygon_parts(geometry):
                feature = QgsFeature(layer.fields())
                feature.setGeometry(part)
                features.append(feature)
        if features and not layer.dataProvider().addFeatures(features)[0]:
            raise ValueError(f"{self.hazard}の処理用レイヤーを作成できませんでした。")
        layer.updateExtents()

    def _read_tile(self, path):
        name = self.layer_name
        layer = QgsVectorLayer(f"{path}|layername={name}", name, "ogr")
        return (layer,) if layer.isValid() else None

    def _request(self):
        request = QgsFeatureRequest().setNoAttributes()
        if self.expression:
            request.setFilterExpression(self.expression)
        return request

    def _build_tile(self, extent):
        request = self._request().setFilterRect(self.to_source.transformBoundingBox(extent))
        candidates = []
        for i, feature in enumerate(self.master.getFeatures(request)):
            if i % 1000 == 0:
                report()
            geometry = feature.geometry()
            # Match the previous scoring path's invalid-geometry filter.
            if geometry.isEmpty() or not geometry.isGeosValid():
                continue
            geometry.transform(self.to_web)
            candidates.append(geometry)

        layer = self._new_layer()
        if candidates:
            # Dissolve first, then clip to the fixed tile. The stored footprints
            # share only their edges, so their areas can be added across tiles.
            dissolved = QgsGeometry.unaryUnion(candidates)
            if dissolved.lastError() or dissolved.isEmpty():
                raise ValueError(f"{self.hazard}を区画内で統合できませんでした: {dissolved.lastError()}")
            self._append_parts(layer, [dissolved.intersection(QgsGeometry.fromRect(extent))])
        return (layer,)

    def _tile(self, key, extent):
        col, row = key
        return flood_area.load_or_build_tile(
            self.directory / f"{col}_{row}", self.master, extent, self.revision,
            self._build_tile, read_cache=self._read_tile,
            write_cache=partial(flood_area.save_cache, hazard=self.hazard), hazard=self.hazard,
        )[0]

    def _check_revision(self):
        if flood_area.history_revision(self.master) != self.revision:
            raise ValueError(f"{self.hazard}の元データが更新されました。再計算してください。")

    def prepare(self, progress):
        tiles = {}
        for feature in self.master.getFeatures(self._request()):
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

        mask = self._new_layer()
        for key, extent in flood_area.tiles_for_extent(bounds):
            tile = self._tile(key, extent)
            candidates = tile.getFeatures(QgsFeatureRequest().setFilterRect(bounds))
            self._append_parts(mask, (feature.geometry().intersection(frame) for feature in candidates))
        self._check_revision()
        return mask
