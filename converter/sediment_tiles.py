"""Import A33 masters and prepare their footprints on the 20 km grid."""

from converter.polygon_tiles import PolygonTiles
from converter.seamless_import import import_vectors

HAZARD = "土砂災害警戒区域"


def import_sediment_files(root_directory, output_path, *, review=None, **options):
    return import_vectors(root_directory, output_path, HAZARD, review=review, **options)


class SedimentTiles(PolygonTiles):
    def __init__(self, master):
        super().__init__(master, hazard=HAZARD, layer_name="sediment_polygons")
