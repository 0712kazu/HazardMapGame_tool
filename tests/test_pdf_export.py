import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtWidgets import QLineEdit
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsFeature,
    QgsGeometry,
    QgsProject,
    QgsRectangle,
    QgsVectorLayer,
)

from hmg_utils import _move_layer_node
from ui.pdf_exporter import PDFExporter


class TestPDFExport(unittest.TestCase):
    def test_moved_layer_stays_registered_after_queued_events(self):
        project = QgsProject.instance()
        group = project.layerTreeRoot().addGroup("HMG layer move test")
        self.addCleanup(project.layerTreeRoot().removeChildNode, group)
        layers = [
            QgsVectorLayer("Point?crs=EPSG:3857", name, "memory")
            for name in ("standard", "relief", "hillshade")
        ]
        layer_ids = [layer.id() for layer in layers]
        self.addCleanup(project.removeMapLayers, layer_ids)
        project.addMapLayers(layers)

        for layer in layers:
            _move_layer_node(layer, group)
        _move_layer_node(layers[0], group, 2)
        _move_layer_node(layers[2], group, 0)
        QCoreApplication.processEvents()

        self.assertEqual(
            [node.layerId() for node in group.children()],
            [layer_ids[2], layer_ids[1], layer_ids[0]],
        )
        self.assertTrue(all(project.mapLayer(layer_id) for layer_id in layer_ids))

    def test_pdf_map_uses_frame_crs_in_geographic_project(self):
        project = QgsProject.instance()
        original_crs = project.crs()
        self.addCleanup(project.setCrs, original_crs)
        project_crs = QgsCoordinateReferenceSystem("EPSG:4326")
        project.setCrs(project_crs)

        frame = QgsVectorLayer("Polygon?crs=EPSG:3857", "waku", "memory")
        bounds = QgsRectangle(15500000, 4250000, 15508410, 4255940)
        feature = QgsFeature()
        feature.setGeometry(QgsGeometry.fromRect(bounds))
        self.assertTrue(frame.dataProvider().addFeatures([feature])[0])
        frame.updateExtents()
        project.addMapLayer(frame)
        self.addCleanup(project.removeMapLayer, frame.id())

        manager = project.layoutManager()
        existing_layouts = manager.layouts()
        with tempfile.TemporaryDirectory() as directory:
            exporter = PDFExporter.__new__(PDFExporter)
            exporter.main = SimpleNamespace(
                pdf_map_title=QLineEdit("HMG PDF test"),
                pdf_map_copyright=QLineEdit(),
                pdf_folder=SimpleNamespace(filePath=lambda: directory),
            )
            exporter._export_pdf("map.pdf")
            self.assertGreater((Path(directory) / "map.pdf").stat().st_size, 0)

        (created,) = [
            layout for layout in manager.layouts() if layout not in existing_layouts
        ]
        self.addCleanup(manager.removeLayout, created)
        map_item = created.itemById("tcg_map")
        self.assertEqual(map_item.crs(), frame.crs())
        self.assertTrue(map_item.extent().contains(bounds))
        self.assertEqual(project.crs(), project_crs)
