from qgis.core import QgsFeature, QgsGeometry, QgsProject, QgsRectangle, QgsVectorFileWriter, QgsVectorLayer

from converter.landuse import LanduseTiles
from converter.mesh_maker import exclude_offshore_mesh


def _rectangles(field, rows):
    layer = QgsVectorLayer(f"Polygon?crs=EPSG:3857&field={field}", "rectangles", "memory")
    features = []
    for bounds, value in rows:
        feature = QgsFeature(layer.fields())
        feature.setGeometry(QgsGeometry.fromRect(QgsRectangle(*bounds)))
        feature.setAttributes([value])
        features.append(feature)
    assert layer.dataProvider().addFeatures(features)[0]
    layer.updateExtents()
    return layer


def test_inland_threshold_with_land_across_tile_boundary(qgis_app, tmp_path):
    landuse = _rectangles("L03b_002:string", [
        ((19995, 0, 20005, 100), "0500"),
        ((20060, 0, 20069, 100), "0700"),
        ((19950, 0, 19995, 100), "1100"),
        ((20005, 0, 20050, 100), "1500"),
        ((20150, 0, 20250, 100), "1500"),
    ])
    mesh = _rectangles("id:integer", [
        ((19950, 0, 20050, 100), 1),
        ((20050, 0, 20150, 100), 2),
        ((20150, 0, 20250, 100), 3),
    ])
    path = tmp_path / "l03_landuse_2021.gpkg"
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    saved = QgsVectorFileWriter.writeAsVectorFormatV3(
        landuse, str(path), QgsProject.instance().transformContext(), options
    )
    assert saved[0] == QgsVectorFileWriter.NoError
    master = QgsVectorLayer(str(path), "landuse", "ogr")
    tiles = LanduseTiles(master)
    tiles.prepare(lambda completed, total: None)
    result = exclude_offshore_mesh(mesh, master, 10, land_mask=tiles.mask_for_frame(mesh))
    assert [(feature["id"], feature["land_rate"]) for feature in result.getFeatures()] == [(1, 0.1)]
