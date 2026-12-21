"""Import the 2021 land-use snapshot and derive land-only processing tiles."""

from pathlib import Path
import re

from constants import SEAMLESS_FILE_LANDUSE, SEAMLESS_FILE_LANDUSE_2021
from converter.polygon_tiles import PolygonTiles
from converter.import_history import execute_sql
from converter.seamless_import import import_vectors, is_polygon


LANDUSE_FIELD = "L03b_002"
LEGACY_LANDUSE_FIELD = "土地利用種"
HAZARD = "土地利用"
SHEET_NAME = re.compile(r"L03-b-(?:21|2021)_(\d{4})(?:[-_](?:jgd2011|tky))?", re.IGNORECASE)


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


def _accept_landuse(layer, path):
    match = SHEET_NAME.fullmatch(path.stem)
    if not match:
        return False
    definition = layer.GetLayerDefn()
    if (not is_polygon(layer) or layer.GetSpatialRef() is None
            or any(definition.GetFieldIndex(name) < 0 for name in ("L03b_001", LANDUSE_FIELD))):
        raise ValueError("土地利用種別、メッシュコード、座標系、形状を確認してください。")
    sheet = match[1]
    layer.SetAttributeFilter(f'"L03b_001" IS NULL OR "L03b_001" NOT LIKE \'{sheet}%\'')
    try:
        if layer.GetNextFeature() is not None:
            raise ValueError(f"ファイル名と地物の1次メッシュコードが一致しません（{sheet}）。")
    finally:
        layer.SetAttributeFilter(None)
    return True


def _replace_landuse_sheet(target, item, _source):
    # The 2021 master holds one snapshot per published mesh, including when the
    # same sheet is corrected later. Its previous import records stay in the master.
    sheet = SHEET_NAME.fullmatch(item.path.stem)[1]
    layer = Path(target.GetDescription()).stem
    index = f"{layer}_sheet"
    execute_sql(target, f'CREATE INDEX IF NOT EXISTS "{index}" ON "{layer}" ("L03b_001")')
    execute_sql(
        target, f"""DELETE FROM "{layer}" WHERE "L03b_001" >= '{sheet}'
        AND "L03b_001" < '{int(sheet) + 1:04d}'"""
    )


def import_landuse_2021(root_directory, output_directory, *, review=None, **options):
    destination = Path(output_directory) / SEAMLESS_FILE_LANDUSE_2021
    return import_vectors(
        root_directory, destination, HAZARD, accepts=_accept_landuse,
        before_append=_replace_landuse_sheet, formats=(".shp",), review=review, **options,
    )
