"""Prepare non-overlapping A33 footprints on the shared 20 km grid."""

from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal, ogr
from converter.polygon_tiles import PolygonTiles
from converter.vector_import import translate_to_gpkg
from hmg_utils import extract_sjis_zip, get_shapefiles_from_dir


HAZARD = "土砂災害警戒区域"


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


class SedimentTiles(PolygonTiles):
    def __init__(self, master):
        super().__init__(master, hazard=HAZARD, layer_name="sediment_polygons")
