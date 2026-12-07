"""Import the flood-depth layers used by the seamless-data workflow."""

from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal

from converter.inundation_categories import (
    FLOOD_V1_FIELDS,
    FLOOD_V2_FIELDS,
    FLOOD_V2_LEGACY_FIELDS,
)
from converter.vector_import import translate_to_gpkg
from hmg_utils import extract_sjis_zip

_DEPTH_FIELDS = {
    field.lower()
    for field in (*FLOOD_V1_FIELDS, *FLOOD_V2_FIELDS, *FLOOD_V2_LEGACY_FIELDS)
}


def import_flood_files(root_directory, output_path):
    """Stage GeoJSON and shapefiles, then append to or create the history layer."""
    input_root = Path(root_directory)
    destination = Path(output_path)
    with TemporaryDirectory(dir=destination.parent) as temporary_directory:
        temporary = Path(temporary_directory)
        extracted = []
        for index, archive in enumerate(sorted(input_root.iterdir())):
            if archive.is_file() and archive.suffix.lower() == ".zip":
                directory = temporary / str(index)
                directory.mkdir()
                extract_sjis_zip(str(archive), str(directory))
                extracted.append(directory)
        staged = temporary / destination.name
        for root in (input_root, *extracted):
            for path in sorted(root.rglob("*")):
                # The output directory may sit below the source folder.
                if temporary in path.parents and root == input_root:
                    continue
                extension = path.suffix.lower()
                if extension not in (".geojson", ".shp") or not path.is_file():
                    continue
                options = ["ENCODING=CP932"] if extension == ".shp" else []
                source = gdal.OpenEx(str(path), gdal.OF_VECTOR, open_options=options)
                if source is None:
                    raise ValueError(f"洪水データを開けません: {path.name}")
                layer = source.GetLayer()
                fields = {field.GetName().lower() for field in layer.schema}
                layer = None
                # Distribution ZIPs can include duration and building damage layers.
                if _DEPTH_FIELDS.intersection(fields):
                    translate_to_gpkg(staged, source, destination.stem, "洪水")

        if not staged.exists():
            raise ValueError("洪水フォルダーに浸水区分を持つGeoJSONまたはシェープファイルがありません。")
        if destination.exists():
            translate_to_gpkg(destination, str(staged), destination.stem, "洪水")
        else:
            staged.replace(destination)
