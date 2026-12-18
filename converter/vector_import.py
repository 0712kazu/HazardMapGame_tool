"""Shared GeoPackage translation for hazard data."""

from osgeo import gdal

from converter.job_progress import translation_options


def translate_to_gpkg(destination, source, layer_name, hazard, *, sql=None, source_crs=None):
    append = destination.exists()
    target_crs = "EPSG:4326"
    if append:
        target = gdal.OpenEx(str(destination), gdal.OF_VECTOR)
        if target is None:
            raise ValueError(f"{hazard}データの出力先を開けません: {destination.name}")
        target_layer = target.GetLayerByName(layer_name)
        if target_layer is None:
            raise ValueError(f"{hazard}レイヤーが見つかりません: {layer_name}")
        projection = target_layer.GetSpatialRef()
        if projection is not None:
            target_crs = projection.ExportToWkt()
        projection = target_layer = target = None
    result = _translate(str(destination), source, layer_name, target_crs, append, sql, "unlimited", source_crs)
    if result is None:
        raise ValueError(gdal.GetLastErrorMsg() or f"{hazard}データの取り込みに失敗しました。")
    result.FlushCache()


def append_in_transaction(target, source, layer_name, hazard, *, sql=None, source_crs=None):
    layer = target.GetLayerByName(layer_name)
    if layer is None:
        raise ValueError(f"{hazard}レイヤーが見つかりません: {layer_name}")
    projection = layer.GetSpatialRef()
    crs = projection.ExportToWkt() if projection is not None else "EPSG:4326"
    projection = layer = None
    # The caller owns the GeoPackage transaction and also writes the history row.
    if not _translate(target, source, layer_name, crs, True, sql, 0, source_crs):
        raise ValueError(gdal.GetLastErrorMsg() or f"{hazard}データの取り込みに失敗しました。")


def _translate(target, source, layer_name, crs, append, sql, transaction_size, source_crs):
    return gdal.VectorTranslate(
        target, source,
        format="GPKG",
        layerName=layer_name,
        SQLStatement=sql,
        accessMode="append" if append else None,
        addFields=append,
        geometryType="PROMOTE_TO_MULTI",
        srcSRS=source_crs,
        dstSRS=crs,
        makeValid=True,
        transactionSize=transaction_size,
        options=["-unsetFid"],
        **translation_options(),
    )
