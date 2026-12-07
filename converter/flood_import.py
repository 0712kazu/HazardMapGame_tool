"""Import the flood-depth layers used by the seamless-data workflow."""

from pathlib import Path
from tempfile import TemporaryDirectory

from osgeo import gdal

from converter.inundation_categories import (
    FLOOD_V1_FIELDS,
    FLOOD_V2_FIELDS,
    FLOOD_V2_LEGACY_FIELDS,
)
from hmg_utils import extract_sjis_zip

_DEPTH_FIELDS = {
    field.lower()
    for field in (*FLOOD_V1_FIELDS, *FLOOD_V2_FIELDS, *FLOOD_V2_LEGACY_FIELDS)
}


def _translate(destination, source, layer_name):
    append = destination.exists()
    target_crs = "EPSG:4326"
    if append:
        target = gdal.OpenEx(str(destination), gdal.OF_VECTOR)
        if target is None:
            raise ValueError(f"洪水データの出力先を開けません: {destination.name}")
        target_layer = target.GetLayerByName(layer_name)
        if target_layer is None:
            raise ValueError(f"洪水レイヤーが見つかりません: {layer_name}")
        projection = target_layer.GetSpatialRef()
        if projection is not None:
            target_crs = projection.ExportToWkt()
        projection = target_layer = target = None
    result = gdal.VectorTranslate(
        str(destination), source,
        format="GPKG",
        layerName=layer_name,
        accessMode="append" if append else None,
        addFields=append,
        geometryType="PROMOTE_TO_MULTI",
        dstSRS=target_crs,
        makeValid=True,
        transactionSize="unlimited",
        options=["-unsetFid"],
    )
    if result is None:
        raise ValueError(gdal.GetLastErrorMsg() or "洪水データの取り込みに失敗しました。")
    result.FlushCache()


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
                    _translate(staged, source, destination.stem)

        if not staged.exists():
            raise ValueError("洪水フォルダーに浸水区分を持つGeoJSONまたはシェープファイルがありません。")
        if destination.exists():
            _translate(destination, str(staged), destination.stem)
        else:
            staged.replace(destination)
