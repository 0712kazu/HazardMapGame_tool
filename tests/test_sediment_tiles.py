import json

from qgis.core import QgsFeature, QgsGeometry, QgsProject, QgsRectangle, QgsVectorFileWriter, QgsVectorLayer

from converter.sediment_tiles import SedimentTiles


def _add_rectangle(layer, bounds):
    feature = QgsFeature(layer.fields())
    feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(*bounds)))
    assert layer.dataProvider().addFeatures([feature])[0]
    layer.updateExtents()


def test_overlap_and_updates_across_fixed_tile_boundary(qgis_app, tmp_path):
    source = QgsVectorLayer("Polygon?crs=EPSG:3857", "raw_sediment", "memory")
    _add_rectangle(source, (19970, 10, 20030, 30))
    _add_rectangle(source, (19980, 10, 20040, 30))
    path = tmp_path / "a33_sediments.gpkg"
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    written = QgsVectorFileWriter.writeAsVectorFormatV3(
        source, str(path), QgsProject.instance().transformContext(), options
    )
    assert written[0] == QgsVectorFileWriter.NoError

    master = QgsVectorLayer(str(path), "master", "ogr")
    tiles = SedimentTiles(master)
    tiles.prepare(lambda completed, total: None)
    frame = QgsVectorLayer("Polygon?crs=EPSG:3857", "frame", "memory")
    _add_rectangle(frame, (19960, 0, 20060, 40))
    mask = tiles.mask_for_frame(frame)
    assert sorted(feature.geometry().area() for feature in mask.getFeatures()) == [600, 800]
    assert master.featureCount() == 2

    def signatures():
        return {
            state.parent.name: json.loads(state.read_text(encoding="utf-8"))["signature"]
            for state in tiles.directory.glob("*/current.json")
        }

    before = signatures()
    _add_rectangle(master, (20045, 10, 20055, 30))
    updated = SedimentTiles(QgsVectorLayer(str(path), "updated", "ogr")).mask_for_frame(frame)
    assert sorted(feature.geometry().area() for feature in updated.getFeatures()) == [200, 600, 800]
    after = signatures()
    assert after["0_0"] == before["0_0"]
    assert after["1_0"] != before["1_0"]
