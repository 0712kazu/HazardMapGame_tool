"""Import the 2021 land-use snapshot and derive land-only processing tiles."""

from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from osgeo import gdal, ogr

from constants import SEAMLESS_FILE_LANDUSE, SEAMLESS_FILE_LANDUSE_2021
from converter.polygon_tiles import PolygonTiles
from converter.vector_import import translate_to_gpkg


LANDUSE_FIELD = "L03b_002"
LEGACY_LANDUSE_FIELD = "土地利用種"
HAZARD = "土地利用"
SHEET_NAME = re.compile(r"L03-b-(?:21|2021)_(\d{4})(?:[-_](?:jgd2011|tky))?", re.IGNORECASE)
SHAPE_COMPONENTS = {".shp", ".shx", ".dbf", ".prj", ".cpg"}


def landuse_master_path(directory):
    folder = Path(directory)
    current = folder / SEAMLESS_FILE_LANDUSE_2021
    return current if current.is_file() else folder / SEAMLESS_FILE_LANDUSE


def landuse_category_field(layer):
    for name in (LANDUSE_FIELD, LEGACY_LANDUSE_FIELD):
        index = layer.fields().lookupField(name)
        if index >= 0:
            return layer.fields()[index].name()
    raise ValueError(f"土地利用種別の列「{LANDUSE_FIELD}」が見つかりません。")


def land_expression(field):
    return f'"{field}" NOT IN (\'1100\', \'1500\')'


class LanduseTiles(PolygonTiles):
    def __init__(self, master):
        super().__init__(
            master, hazard=HAZARD, layer_name="land_polygons",
            expression=land_expression(landuse_category_field(master)),
        )


def import_landuse_2021(root_directory, output_directory):
    """Publish a new master from the selected 2021 SHP sheets, preserving the legacy master."""
    root = Path(root_directory)
    destination = Path(output_directory) / SEAMLESS_FILE_LANDUSE_2021
    destination.parent.mkdir(parents=True, exist_ok=True)

    with TemporaryDirectory(dir=destination.parent) as directory:
        temporary = Path(directory)
        sheets = {}
        for path in sorted(root.rglob("*")):
            if path.suffix.lower() == ".shp" and (match := SHEET_NAME.fullmatch(path.stem)):
                sheets.setdefault(match[1], path)
        for index, path in enumerate(sorted(root.rglob("*.zip"))):
            with ZipFile(path) as archive:
                members = {}
                for member in archive.namelist():
                    source_path = Path(member)
                    if source_path.suffix.lower() not in SHAPE_COMPONENTS:
                        continue
                    if match := SHEET_NAME.fullmatch(source_path.stem):
                        key = (match[1], source_path.parent, source_path.stem)
                        members.setdefault(key, {})[source_path.suffix.lower()] = member
                for (sheet, _, stem), components in members.items():
                    if sheet in sheets or ".shp" not in components:
                        continue
                    extracted = temporary / str(index) / sheet
                    extracted.mkdir(parents=True)
                    for suffix, member in components.items():
                        (extracted / f"{stem}{suffix}").write_bytes(archive.read(member))
                    sheets[sheet] = extracted / f"{stem}.shp"

        if not sheets:
            raise ValueError("2021年度版の土地利用細分メッシュのシェープファイルがありません。")
        stage = temporary / destination.name
        for _, path in sorted(sheets.items()):
            source = gdal.OpenEx(str(path), gdal.OF_VECTOR, open_options=["ENCODING=CP932"])
            if source is None:
                raise ValueError(f"土地利用データを開けません: {path.name}")
            with source:
                layer = source.GetLayer()
                if (ogr.GT_Flatten(layer.GetGeomType()) not in (ogr.wkbPolygon, ogr.wkbMultiPolygon)
                        or layer.GetSpatialRef() is None
                        or layer.GetLayerDefn().GetFieldIndex(LANDUSE_FIELD) < 0):
                    raise ValueError(f"土地利用データの座標系・形状・属性を確認してください: {path.name}")
                layer = None
                translate_to_gpkg(stage, source, destination.stem, HAZARD)

        stage.replace(destination)
    return destination
