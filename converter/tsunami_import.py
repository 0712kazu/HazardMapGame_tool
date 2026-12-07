"""Preserve tsunami classes and editions from public A40 distributions."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory

from osgeo import gdal, ogr

from converter.vector_import import translate_to_gpkg
from hmg_utils import extract_sjis_zip

TSUNAMI_EDITION_FIELD = "hmg_year"


def tsunami_edition(name):
    match = re.search(r"A40[-_](\d{4}|\d{2})(?=[_-]|$)", name, re.IGNORECASE)
    if match is None:
        return None
    year = int(match[1])
    return year + 2000 if len(match[1]) == 2 else year


def _datasets(folder, excluded=None):
    # Official ZIPs can contain the same layer in both formats.
    preferred = {}
    for path in sorted(folder.rglob("*")):
        if excluded is not None and excluded in path.parents:
            continue
        extension = path.suffix.lower()
        if extension not in (".geojson", ".shp") or not path.is_file():
            continue
        key = (path.parent, path.stem.lower())
        if extension == ".geojson" or key not in preferred:
            preferred[key] = path
    return preferred.values()


def import_tsunami_files(root_directory, output_path):
    input_root = Path(root_directory)
    destination = Path(output_path)
    with TemporaryDirectory(dir=destination.parent) as directory:
        temporary = Path(directory)
        archive_folders = []
        for i, archive in enumerate(sorted(input_root.iterdir())):
            if archive.is_file() and archive.suffix.lower() == ".zip":
                folder = temporary / str(i)
                folder.mkdir()
                extract_sjis_zip(str(archive), str(folder))
                archive_folders.append((folder, tsunami_edition(archive.stem)))

        stage = temporary / destination.name
        for folder, archive_year in [(input_root, None), *archive_folders]:
            for path in _datasets(folder, temporary if folder == input_root else None):
                options = ["ENCODING=CP932"] if path.suffix.lower() == ".shp" else []
                source = gdal.OpenEx(str(path), gdal.OF_VECTOR, open_options=options)
                if source is None:
                    raise ValueError(f"津波データを開けません: {path.name}")
                # Windows cannot remove the extracted files while GDAL owns them.
                with source:
                    layer = source.GetLayer()
                    fields = {field.GetName().lower(): field.GetName() for field in layer.schema}
                    category = fields.get("a40_003")
                    if category is None or ogr.GT_Flatten(layer.GetGeomType()) not in (
                        ogr.wkbPolygon, ogr.wkbMultiPolygon, ogr.wkbUnknown
                    ):
                        continue

                    year = tsunami_edition(path.stem) or archive_year
                    year_sql = str(year) if year is not None else "CAST(NULL AS INTEGER)"
                    name = layer.GetName().replace('"', '""')
                    # Keep source attributes, including the original class spelling.
                    columns = []
                    for key, value in fields.items():
                        if key == TSUNAMI_EDITION_FIELD:
                            continue
                        column = '"' + value.replace('"', '""') + '"'
                        if key == "fid":
                            # Public FIDs can repeat in another release. Retain the
                            # source ID as data and let GeoPackage assign its own.
                            alias = "source_fid"
                            while alias in fields:
                                alias = "_" + alias
                            column += f' AS "{alias}"'
                        columns.append(column)
                    columns.append(f"{year_sql} AS {TSUNAMI_EDITION_FIELD}")
                    sql = f'SELECT {", ".join(columns)} FROM "{name}"'
                    layer = None
                    translate_to_gpkg(stage, source, destination.stem, "津波", sql=sql)

        if not stage.exists():
            raise ValueError("津波フォルダーに浸水区分を持つGeoJSONまたはシェープファイルがありません。")
        if destination.exists():
            translate_to_gpkg(destination, str(stage), destination.stem, "津波")
        else:
            stage.replace(destination)
