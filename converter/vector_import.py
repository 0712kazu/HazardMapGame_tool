"""Shared GeoPackage translation for hazard data."""

from osgeo import gdal


def translate_to_gpkg(destination, source, layer_name, hazard, *, sql=None):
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
    result = gdal.VectorTranslate(
        str(destination), source,
        format="GPKG",
        layerName=layer_name,
        SQLStatement=sql,
        accessMode="append" if append else None,
        addFields=append,
        geometryType="PROMOTE_TO_MULTI",
        dstSRS=target_crs,
        makeValid=True,
        transactionSize="unlimited",
        options=["-unsetFid"],
    )
    if result is None:
        raise ValueError(gdal.GetLastErrorMsg() or f"{hazard}データの取り込みに失敗しました。")
    result.FlushCache()
