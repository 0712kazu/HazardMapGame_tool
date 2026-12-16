from functools import partial
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import processing
from qgis.PyQt.QtCore import QMetaType
from qgis.PyQt.QtWidgets import QProgressBar, QMessageBox
from qgis.core import (
    NULL,
    QgsApplication,
    QgsFeature,
    QgsField,
    QgsGeometry,
    QgsRectangle,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFeatureRequest,
    QgsProcessingFeatureSourceDefinition,
    QgsProcessingFeedback,
    QgsProject,
    QgsVectorLayer,
    QgsWkbTypes,
)
from qgis.gui import QgisInterface

from qgis.core import QgsProcessingFeatureSourceDefinition as qpfsd

import constants
from converter import flood_area
from converter.inundation_updates import inundation_updates, tokyo_bay_extent
from converter.sediment_tiles import SedimentTiles
from converter.inundation_categories import (
    FLOOD_V1_DEPTHS,
    FLOOD_V1_FIELDS,
    FLOOD_V2_DEPTHS,
    FLOOD_V2_FIELDS,
    FLOOD_V2_LEGACY_FIELDS,
    STORM_SURGE_DEPTHS,
    tsunami_category_depths,
    validate_categories,
)
from hmg_utils import add_to_map, remove_layer


_TOKYO_BAY_CACHE_VARIANT = "|tokyo_bay_v2"


def _validate_layer_categories(layer, hazard_name, field_name, allowed_values):
    if layer.fields().lookupField(field_name) == -1:
        raise ValueError(
            f"{hazard_name}の浸水区分フィールド「{field_name}」が見つかりません。"
        )
    values = (
        None if feature[field_name] == NULL else feature[field_name]
        for feature in layer.getFeatures()
    )
    validate_categories(
        hazard_name,
        field_name,
        values,
        allowed_values,
    )


def _clip_with_valid_geometries(
    input_layer: QgsVectorLayer, overlay_layer: QgsVectorLayer
) -> QgsVectorLayer:
    clipped = processing.run(
        "native:clip",
        {
            "INPUT": QgsProcessingFeatureSourceDefinition(
                input_layer.source(),
                selectedFeaturesOnly=False,
                featureLimit=-1,
                flags=qpfsd.FlagOverrideDefaultGeometryCheck,
                geometryCheck=QgsFeatureRequest.GeometrySkipInvalid,
            ),
            "OVERLAY": overlay_layer,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]
    return clipped


def _handle_zero_polygon_hazard(
    mesh_lyr: QgsVectorLayer, target_field: str
) -> QgsVectorLayer:
    mesh_calculated = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": mesh_lyr,
            "FIELD_NAME": target_field,
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": "0",
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]
    message = f"対象領域にポリゴンが存在しないため「{target_field}」の値が0になります。"
    QMessageBox.information(None, "お知らせ", message)
    return mesh_calculated


def _sum_surfaces_intersect_meshes(
    seamless_lyr: QgsVectorLayer,
    mesh_lyr: QgsVectorLayer,
    calculate_field: str,
    value_field="",
) -> QgsVectorLayer:
    # fix_geometries
    seamless_fix = processing.run(
        "native:fixgeometries",
        {
            "INPUT": seamless_lyr,
            "METHOD": 1,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # reproject to 3857
    seamless_reprojected = processing.run(
        "native:reprojectlayer",
        {
            "INPUT": seamless_fix,
            "TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:3857"),
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # Dissolve to avoid overlay polygon
    dissolve_field = []
    # value_field is used to multiply with surface
    if value_field != "":
        dissolve_field = [value_field]

    seamless_dissolved = processing.run(
        "native:dissolve",
        {
            "INPUT": seamless_reprojected,
            "FIELD": dissolve_field,
            "SEPARATE_DISJOINT": False,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    return _sum_prepared_surfaces_intersect_meshes(
        seamless_dissolved, mesh_lyr, calculate_field, value_field
    )


def _sum_prepared_surfaces_intersect_meshes(
    prepared_lyr: QgsVectorLayer,
    mesh_lyr: QgsVectorLayer,
    calculate_field: str,
    value_field="",
) -> QgsVectorLayer:
    # intersect with mesh
    seamless_mesh_intersect = processing.run(
        "native:intersection",
        {
            "INPUT": prepared_lyr,
            "OVERLAY": mesh_lyr,
            "INPUT_FIELDS": [],
            "OVERLAY_FIELDS": ["id"],
            "OVERLAY_FIELDS_PREFIX": "mesh_",
            "OUTPUT": "TEMPORARY_OUTPUT",
            "GRID_SIZE": None,
        },
    )["OUTPUT"]

    # calculate area of intersect polygon
    area_formula = " area(@geometry) "

    # value_field is used to multiply with surface when defined
    if value_field != "":
        area_formula = f" area(@geometry) * {value_field}"

    seamless_mesh_intersect_area = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": seamless_mesh_intersect,
            "FIELD_NAME": "area",
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": area_formula,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # aggregate sum area for each mesh id
    seamless_area_by_mesh = processing.run(
        "native:aggregate",
        {
            "INPUT": seamless_mesh_intersect_area,
            "GROUP_BY": '"mesh_id"',
            "AGGREGATES": [
                {
                    "aggregate": "first_value",
                    "delimiter": ",",
                    "input": '"mesh_id"',
                    "length": 0,
                    "name": "mesh_id",
                    "precision": 0,
                    "sub_type": 0,
                    "type": 4,
                    "type_name": "int8",
                },
                {
                    "aggregate": "sum",
                    "delimiter": ",",
                    "input": '"area"',
                    "length": 0,
                    "name": calculate_field,
                    "precision": 0,
                    "sub_type": 0,
                    "type": 6,
                    "type_name": "double precision",
                },
            ],
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # join with origin mesh
    mesh_join_seamless_area = processing.run(
        "native:joinattributestable",
        {
            "INPUT": mesh_lyr,
            "FIELD": "id",
            "INPUT_2": seamless_area_by_mesh,
            "FIELD_2": "mesh_id",
            "FIELDS_TO_COPY": [calculate_field],
            "METHOD": 1,
            "DISCARD_NONMATCHING": False,
            "PREFIX": "",
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # populate null values with 0
    seamless_sql = (
        f'CASE WHEN "{calculate_field}" > 0 THEN "{calculate_field}" ELSE 0 END'
    )
    seamless_sum_mesh = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": mesh_join_seamless_area,
            "FIELD_NAME": calculate_field,
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": seamless_sql,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    return seamless_sum_mesh


def _mean_mesh_centroid_values(
    seamless_lyr: QgsVectorLayer,
    seamless_field: str,
    mesh_lyr: QgsVectorLayer,
    calculate_field: str,
) -> QgsVectorLayer:
    # reproject to 3857
    seamless_reprojected = processing.run(
        "native:reprojectlayer",
        {
            "INPUT": seamless_lyr,
            "TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:3857"),
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # make centroids of clipped seamless
    seamless_centroids = processing.run(
        "native:pointonsurface",
        {
            "INPUT": seamless_reprojected,
            "ALL_PARTS": False,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # For slope, erase centroids in sediments 土砂
    if (
        calculate_field == constants.field_slope
        and QgsProject.instance().mapLayersByName(
            f"seamless_{constants.field_sediments}"
        )
    ):
        sediments_layer = QgsProject.instance().mapLayersByName(
            f"seamless_{constants.field_sediments}"
        )[0]
        seamless_filtered = processing.run(
            "native:difference",
            {
                "INPUT": seamless_centroids,
                "OVERLAY": sediments_layer,
                "OUTPUT": "TEMPORARY_OUTPUT",
                "GRID_SIZE": None,
            },
        )["OUTPUT"]
        seamless_centroids = seamless_filtered

    # intersect with mesh
    centroids_mesh_intersect = processing.run(
        "native:intersection",
        {
            "INPUT": seamless_centroids,
            "OVERLAY": mesh_lyr,
            "INPUT_FIELDS": [seamless_field],
            "OVERLAY_FIELDS": ["id"],
            "OVERLAY_FIELDS_PREFIX": "mesh_",
            "OUTPUT": "TEMPORARY_OUTPUT",
            "GRID_SIZE": None,
        },
    )["OUTPUT"]

    # aggregate mean value for each mesh id
    centroids_mean_by_mesh = processing.run(
        "native:aggregate",
        {
            "INPUT": centroids_mesh_intersect,
            "GROUP_BY": '"mesh_id"',
            "AGGREGATES": [
                {
                    "aggregate": "first_value",
                    "delimiter": ",",
                    "input": '"mesh_id"',
                    "length": 0,
                    "name": "mesh_id",
                    "precision": 0,
                    "sub_type": 0,
                    "type": 4,
                    "type_name": "int8",
                },
                {
                    "aggregate": "mean",
                    "delimiter": ",",
                    "input": f'"{seamless_field}"',
                    "length": 0,
                    "name": f"{calculate_field}",
                    "precision": 0,
                    "sub_type": 0,
                    "type": 6,
                    "type_name": "double precision",
                },
            ],
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # join with origin mesh
    mesh_join_seamless_mean = processing.run(
        "native:joinattributestable",
        {
            "INPUT": mesh_lyr,
            "FIELD": "id",
            "INPUT_2": centroids_mean_by_mesh,
            "FIELD_2": "mesh_id",
            "FIELDS_TO_COPY": [calculate_field],
            "METHOD": 1,
            "DISCARD_NONMATCHING": False,
            "PREFIX": "",
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    # populate null values with 0
    seamless_sql = (
        f'CASE WHEN "{calculate_field}" > 0 THEN "{calculate_field}" ELSE 0 END'
    )
    seamless_centroid_mean_mesh = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": mesh_join_seamless_mean,
            "FIELD_NAME": calculate_field,
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": seamless_sql,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    return seamless_centroid_mean_mesh


def _adjust_inland_score(layer: QgsVectorLayer, hazard_field: str) -> QgsVectorLayer:
    return processing.run(
        "native:fieldcalculator",
        {
            "INPUT": layer,
            "FIELD_NAME": hazard_field,
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": f' "{hazard_field}"  /  "land_rate" ',
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]


def _make_depth_sql(kozui_layer: QgsVectorLayer, source_name=None) -> str:
    fields = {name.lower(): name for name in kozui_layer.fields().names()}
    cases, zero_cases = [], []
    formats = (
        (FLOOD_V1_FIELDS, FLOOD_V1_DEPTHS),
        (FLOOD_V2_LEGACY_FIELDS, FLOOD_V2_DEPTHS),
        (FLOOD_V2_FIELDS, FLOOD_V2_DEPTHS),
    )
    for candidates, depths in formats:
        for canonical in candidates:
            field = fields.get(canonical.lower())
            if field is None:
                continue

            request = QgsFeatureRequest()
            guard = ""
            if canonical in FLOOD_V2_LEGACY_FIELDS:
                # In a merged layer the modern fields are NULL on old rows.
                # The rank and extra attributes identify rows of the river schema
                # even if the modern depth rank itself is NULL.
                modern_fields = [
                    fields[name.lower()]
                    for digit in "5678"
                    if (name := canonical[:-1] + digit).lower() in fields
                ]
                if modern_fields:
                    old_row = " AND ".join(f'"{name}" IS NULL' for name in modern_fields)
                    request.setFilterExpression(old_row)
                    guard = old_row + " AND "

            request.setFlags(QgsFeatureRequest.NoGeometry)
            request.setSubsetOfAttributes([field], kozui_layer.fields())
            validate_categories(
                "洪水", field,
                (None if f[field] == NULL else f[field] for f in kozui_layer.getFeatures(request)),
                depths,
            )
            expression = f'{guard}CAST("{field}" AS REAL)'
            for code, depth in depths.items():
                cases.append(f"WHEN {expression} = {code} THEN {depth}")
            zero_cases.append(f"WHEN {expression} = 0 THEN 0")

    if not cases:
        raise ValueError("洪水の浸水区分フィールドが見つかりません。")

    # Apply the known categories before falling back to explicit zeros. The
    # virtual layer must retain fractional depths regardless of its first row.
    return (
        "SELECT geometry, CASE " + " ".join(cases + zero_cases)
        + f' ELSE NULL END AS depth /*:real*/ FROM "{source_name or kozui_layer.name()}"'
    )


def _clip_area_history(history, extent, feedback):
    frame = QgsVectorLayer("Polygon?crs=EPSG:3857", "hazard_extent", "memory")
    feature = QgsFeature(frame.fields())
    feature.setGeometry(QgsGeometry.fromRect(extent))
    frame.dataProvider().addFeatures([feature])
    frame.updateExtents()
    source = QgsProcessingFeatureSourceDefinition(
        history.source(),
        flags=qpfsd.FlagOverrideDefaultGeometryCheck,
        geometryCheck=QgsFeatureRequest.GeometrySkipInvalid,
    )
    extracted = processing.run(
        "native:extractbylocation",
        {"INPUT": source, "PREDICATE": [0], "INTERSECT": frame, "OUTPUT": "TEMPORARY_OUTPUT"},
        feedback=feedback,
    )["OUTPUT"]
    clipped = processing.run(
        "native:clip", {"INPUT": extracted, "OVERLAY": frame, "OUTPUT": "TEMPORARY_OUTPUT"},
        feedback=feedback,
    )["OUTPUT"]
    if clipped.featureCount() == 0:
        return clipped
    return processing.run(
        "native:fixgeometries", {"INPUT": clipped, "METHOD": 1, "OUTPUT": "TEMPORARY_OUTPUT"},
        feedback=feedback,
    )["OUTPUT"]


def _standardize_flood_depth(fixed, feedback):
    project = QgsProject.instance()
    project.addMapLayer(fixed, False)
    try:
        return processing.run(
            "qgis:executesql",
            {"INPUT_DATASOURCES": [fixed], "INPUT_QUERY": _make_depth_sql(fixed, "input1"),
             "OUTPUT": "TEMPORARY_OUTPUT"},
            feedback=feedback,
        )["OUTPUT"]
    finally:
        project.removeMapLayer(fixed.id())


def tokyo_bay_intersects(waku):
    return tokyo_bay_extent(waku.crs()).intersects(waku.extent())


def tokyo_bay_surge_source(surge, waku):
    transform = QgsCoordinateTransform(waku.crs(), surge.crs(), QgsProject.instance())
    bounds = tokyo_bay_extent(surge.crs()).intersect(transform.transformBoundingBox(waku.extent()))
    if bounds.isEmpty():
        return None
    selected = _tokyo_surge_layer(surge)
    request = QgsFeatureRequest().setFilterRect(bounds).setFlags(QgsFeatureRequest.ExactIntersect).setLimit(1)
    return selected if next(selected.getFeatures(request), None) is not None else None


def _tokyo_surge_layer(surge):
    code_column = surge.fields().lookupField("A49_002")
    if code_column < 0:
        raise ValueError("高潮の都道府県コード「A49_002」が見つかりません。")
    selected = QgsVectorLayer(surge.source(), "東京湾の高潮", surge.providerType())
    code_field = surge.fields().at(code_column).name()
    tokyo = f'"{code_field}" = \'13\''
    if surge.subsetString():
        tokyo = f"({surge.subsetString()}) AND ({tokyo})"
    if not selected.setSubsetString(tokyo):
        raise ValueError("東京都の高潮データを抽出できませんでした。")
    return selected


def _standardize_tsunami_depth(layer, feedback, *, use_tokyo_surge=False):
    field = layer.fields().lookupField("A40_003")
    if field == -1:
        raise ValueError("津波の浸水区分フィールド「A40_003」が見つかりません。")
    if use_tokyo_surge and tokyo_bay_extent(layer.crs()).intersects(layer.extent()):
        records = _tokyo_bay_records(layer, field, "A40_002", keep_tokyo=False)
    else:
        records = [(feature.geometry(), feature[field]) for feature in layer.getFeatures()]
    depths = tsunami_category_depths(None if label == NULL else label for _, label in records)
    return _make_depth_layer(layer, records, depths)


def _standardize_tokyo_surge_depth(layer, feedback):
    field = layer.fields().lookupField("A49_003")
    if field == -1:
        raise ValueError("高潮の浸水区分フィールド「A49_003」が見つかりません。")
    records = _tokyo_bay_records(layer, field, "A49_002", keep_tokyo=True)
    labels = [label for _, label in records if label != NULL]
    validate_categories("高潮", "A49_003", labels, STORM_SURGE_DEPTHS)
    depths = {label: 0 if str(label).strip() in {"0", "0.0"} else STORM_SURGE_DEPTHS[label] for label in labels}
    return _make_depth_layer(layer, records, depths)


def _tokyo_bay_records(layer, depth_field, code_field, *, keep_tokyo):
    prefecture = layer.fields().lookupField(code_field)
    if prefecture < 0:
        raise ValueError(f"都道府県コード「{code_field}」が見つかりません。")
    extent = tokyo_bay_extent(layer.crs())
    frame = QgsGeometry.fromRect(extent)
    records = []
    for feature in layer.getFeatures():
        geometry = feature.geometry()
        bounds = geometry.boundingBox()
        code = str(feature[prefecture]).strip()
        in_bay = extent.intersects(bounds)
        if keep_tokyo:
            if code != "13" or not in_bay:
                continue
            if not extent.contains(bounds):
                geometry = geometry.intersection(frame)
        elif in_bay and code not in {"12", "14"}:
            if extent.contains(bounds):
                continue
            geometry = geometry.difference(frame)
        if geometry.lastError():
            raise ValueError(f"東京湾の浸水範囲を切り分けられませんでした: {geometry.lastError()}")
        if not geometry.isEmpty():
            records.append((geometry, feature[depth_field]))
    return records


def _make_depth_layer(layer, records, depths):
    standard = QgsVectorLayer(
        "MultiPolygon?field=depth:double",
        "inundation_depth", "memory",
    )
    standard.setCrs(layer.crs())
    features = []
    for geometry, category in records:
        if category == NULL:
            continue
        feature = QgsFeature(standard.fields())
        geometry.convertGeometryCollectionToSubclass(QgsWkbTypes.PolygonGeometry)
        geometry.convertToMultiType()
        if geometry.isEmpty():
            continue
        feature.setGeometry(geometry)
        feature.setAttributes([depths[category]])
        features.append(feature)
    if features and not standard.dataProvider().addFeatures(features)[0]:
        raise ValueError("浸水深レイヤーを作成できませんでした。")
    standard.updateExtents()
    return standard


def seamless2hmg_kosui(
    kozui_lyr: QgsVectorLayer,
    waku_lyr: QgsVectorLayer,
    mesh_lyr: QgsVectorLayer,
    qgis_iface: QgisInterface,
) -> QgsVectorLayer:
    return _area_weighted_hazard(
        kozui_lyr, waku_lyr, mesh_lyr, qgis_iface,
        field=constants.field_kozui, hazard="洪水", standardize=_standardize_flood_depth,
    )


def _build_area_tile(history, extent, standardize, feedback):
    clipped = _clip_area_history(history, extent, feedback)
    if clipped.featureCount():
        standardized = processing.run(
            "native:reprojectlayer",
            {"INPUT": standardize(clipped, feedback),
             "TARGET_CRS": QgsCoordinateReferenceSystem("EPSG:3857"),
             "OUTPUT": "TEMPORARY_OUTPUT"},
            feedback=feedback,
        )["OUTPUT"]
    else:
        standardized = QgsVectorLayer(
            "Polygon?crs=EPSG:3857&field=depth:double", "empty_depth", "memory",
        )
    depths = flood_area.maximum_depth_areas(standardized, extent)
    return flood_area.volume_cells(depths, extent), depths


def _area_cache_directory(history, field, variant=""):
    source_key = sha256((history.source() + variant).encode()).hexdigest()
    profile = Path(QgsApplication.qgisSettingsDirPath())
    return profile / "hmg" / f"{field}_area" / source_key


def prepare_imported_inundation_tiles(path, field, progress):
    """Prepare only the master regions changed by committed imports."""
    updates = inundation_updates(path)
    if not updates:
        return 0, []
    history = QgsVectorLayer(str(path), field, "ogr")
    is_surge = field == constants.field_tokyo_surge
    if is_surge and history.isValid():
        history = _tokyo_surge_layer(history)
    revision = flood_area.history_revision(history)
    if not history.isValid() or revision is None:
        raise ValueError(f"浸水履歴を開けません: {path}")
    standardize = {
        constants.field_kozui: _standardize_flood_depth,
        constants.field_tsunami: _standardize_tsunami_depth,
        constants.field_tokyo_surge: _standardize_tokyo_surge_depth,
    }[field]
    cache_dir = _area_cache_directory(history, field, _TOKYO_BAY_CACHE_VARIANT if is_surge else "")
    coastal_cache = (
        _area_cache_directory(history, field, _TOKYO_BAY_CACHE_VARIANT)
        if field == constants.field_tsunami else None
    )
    pending = []
    for col, row, generation in updates:
        marker = cache_dir / f"{col}_{row}" / "import-generation"
        if marker.is_file() and marker.read_text(encoding="ascii") == generation:
            continue
        pending.append((col, row, generation, marker))

    feedback = QgsProcessingFeedback()
    progress(0, len(pending))
    errors = []
    for index, (col, row, generation, marker) in enumerate(pending, start=1):
        extent = flood_area.tile_extent(col, row)
        try:
            _prepare_area_tile(history, marker.parent, extent, revision, standardize, feedback)
            if coastal_cache is not None:
                coastal_tile = coastal_cache / marker.parent.name
                if coastal_tile.is_dir():
                    _prepare_area_tile(
                        history, coastal_tile, extent, revision,
                        partial(_standardize_tsunami_depth, use_tokyo_surge=True), feedback,
                    )
            with TemporaryDirectory(dir=marker.parent) as temporary:
                staged = Path(temporary) / marker.name
                staged.write_text(generation, encoding="ascii")
                staged.replace(marker)
        except Exception as error:
            errors.append(f"区画 {col}_{row}: {error}")
        progress(index, len(pending))
    return len(pending) - len(errors), errors


def _prepare_area_tile(history, directory, extent, revision, standardize, feedback):
    def build(tile_extent):
        return _build_area_tile(history, tile_extent, standardize, feedback)

    if revision is None:
        return build(extent)
    return flood_area.load_or_build_tile(
        directory, history, extent, revision, build, reuse_appended_fields=True,
    )


def _area_display(tile_depths, waku_lyr, field, feedback):
    clipped = [
        processing.run(
            "native:clip", {"INPUT": depths, "OVERLAY": waku_lyr, "OUTPUT": "TEMPORARY_OUTPUT"},
            feedback=feedback,
        )["OUTPUT"]
        for depths in tile_depths if depths.featureCount()
    ]
    if not clipped:
        return QgsVectorLayer(f"Polygon?crs=EPSG:3857&field={field}:double", "empty_depth", "memory")
    display = clipped[0]
    if len(clipped) > 1:
        # Combine features for map display without dissolving any tile geometries.
        display = processing.run(
            "native:mergevectorlayers",
            {"LAYERS": clipped, "ADD_SOURCE_FIELDS": False, "OUTPUT": "TEMPORARY_OUTPUT"},
            feedback=feedback,
        )["OUTPUT"]
    if field != "depth":
        display = processing.run(
            "native:renametablefield",
            {"INPUT": display, "FIELD": "depth", "NEW_NAME": field, "OUTPUT": "TEMPORARY_OUTPUT"},
            feedback=feedback,
        )["OUTPUT"]
    return display


def _area_weighted_hazard(
    history, waku_lyr, mesh_lyr, qgis_iface, *, field, hazard, standardize,
    scale=1.0, display_depth_field="depth", cache_variant="",
):
    message_bar = qgis_iface.messageBar()
    message_bar.clearWidgets()
    progress_message = message_bar.createMessage(hazard, "20m区画を準備しています")
    progress_bar = QProgressBar(progress_message)
    progress_bar.setRange(0, 0)
    progress_message.layout().addWidget(progress_bar)
    message_bar.pushWidget(progress_message)
    try:
        extent = QgsRectangle(waku_lyr.extent())
        extent.combineExtentWith(mesh_lyr.extent())
        revision = flood_area.history_revision(history)
        feedback = QgsProcessingFeedback()
        cache_dir = _area_cache_directory(history, field, cache_variant)
        tiles = list(flood_area.tiles_for_extent(extent))
        progress_bar.setRange(0, len(tiles))
        tile_cells, tile_depths = [], []

        for completed, ((col, row), tile_extent) in enumerate(tiles, start=1):
            cells, depths = _prepare_area_tile(
                history, cache_dir / f"{col}_{row}", tile_extent, revision, standardize, feedback,
            )
            tile_cells.append((tile_extent, cells))
            tile_depths.append(depths)
            progress_bar.setValue(completed)

        display = _area_display(tile_depths, waku_lyr, display_depth_field, feedback)
        result = mesh_lyr.materialize(QgsFeatureRequest())
        provider = result.dataProvider()
        if result.fields().indexFromName(field) == -1:
            if not provider.addAttributes([QgsField(field, QMetaType.Type.Double)]):
                raise ValueError(f"{hazard}のリスク値フィールドを作成できませんでした。")
            result.updateFields()
        index = result.fields().indexFromName(field)
        values = flood_area.apportioned_tile_depths(tile_cells, result)
        if values and not provider.changeAttributeValues({fid: {index: value * scale} for fid, value in values.items()}):
            raise ValueError(f"{hazard}のリスク値を保存できませんでした。")
        result = _adjust_inland_score(result, field)
        if revision is not None and flood_area.history_revision(history) != revision:
            raise ValueError(f"{hazard}の履歴データが計算中に更新されました。リスク値を再計算してください。")
        remove_layer(f"seamless_{field}")
        add_to_map(display, f"seamless_{field}")
        return result
    finally:
        message_bar.popWidget(progress_message)


def seamless2hmg_jisuberi(
    jisuberi_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    jisuberi_clipped = _clip_with_valid_geometries(jisuberi_lyr, waku_lyr)

    # Handle when there is no cliped features
    if jisuberi_clipped.featureCount() == 0:
        jisuberi_mesh = _handle_zero_polygon_hazard(mesh_lyr, constants.field_jisuberi)
        return jisuberi_mesh

    add_to_map(jisuberi_clipped, f"seamless_{constants.field_jisuberi}")

    sum_surface_mesh = _sum_surfaces_intersect_meshes(
        jisuberi_clipped, mesh_lyr, constants.field_jisuberi
    )
    inland_calculated_mesh = _adjust_inland_score(
        sum_surface_mesh, constants.field_jisuberi
    )

    return inland_calculated_mesh


def seamless2hmg_saigai(
    saigai_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    saigai_clipped = _clip_with_valid_geometries(saigai_lyr, waku_lyr)

    # Handle when there is no cliped features
    if saigai_clipped.featureCount() == 0:
        saigai_mesh = _handle_zero_polygon_hazard(mesh_lyr, constants.field_saigai)
        return saigai_mesh

    add_to_map(saigai_clipped, f"seamless_{constants.field_saigai}")

    sum_surface_mesh = _sum_surfaces_intersect_meshes(
        saigai_clipped, mesh_lyr, constants.field_saigai
    )
    inland_calculated_mesh = _adjust_inland_score(
        sum_surface_mesh, constants.field_saigai
    )

    return inland_calculated_mesh


def seamless2hmg_tornado(
    tornado_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    tornado_clipped = _clip_with_valid_geometries(tornado_lyr, waku_lyr)

    # Handle when there is no cliped features
    if tornado_clipped.featureCount() == 0:
        tornado_mesh = _handle_zero_polygon_hazard(mesh_lyr, constants.field_tornado)
        return tornado_mesh

    add_to_map(tornado_clipped, f"seamless_{constants.field_tornado}")

    sum_surface_mesh = _sum_surfaces_intersect_meshes(
        tornado_clipped, mesh_lyr, constants.field_tornado
    )

    return sum_surface_mesh


def seamless2hmg_sediments(
    sediments_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    mask = SedimentTiles(sediments_lyr).mask_for_frame(waku_lyr)
    display_name = f"seamless_{constants.field_sediments}"
    remove_layer(display_name)
    if mask.featureCount() == 0:
        return _handle_zero_polygon_hazard(
            mesh_lyr, constants.field_sediments
        )
    add_to_map(mask, display_name)
    sum_surface_mesh = _sum_prepared_surfaces_intersect_meshes(
        mask, mesh_lyr, constants.field_sediments
    )
    return _adjust_inland_score(sum_surface_mesh, constants.field_sediments)


def seamless2hmg_tsunami(
    tsunami_lyr: QgsVectorLayer,
    mesh_lyr: QgsVectorLayer,
    waku_lyr: QgsVectorLayer,
    qgis_iface: QgisInterface,
    *, use_tokyo_surge: bool = False,
) -> QgsVectorLayer:
    return _area_weighted_hazard(
        tsunami_lyr, waku_lyr, mesh_lyr, qgis_iface,
        field=constants.field_tsunami, hazard="津波",
        standardize=partial(_standardize_tsunami_depth, use_tokyo_surge=use_tokyo_surge),
        scale=flood_area.CELL_AREA,
        display_depth_field="h_tsunami",
        cache_variant=_TOKYO_BAY_CACHE_VARIANT if use_tokyo_surge else "",
    )


def seamless2hmg_tokyo_surge(surge, mesh, waku, qgis_iface):
    return _area_weighted_hazard(
        surge, waku, mesh, qgis_iface,
        field=constants.field_tokyo_surge, hazard="東京湾の高潮",
        standardize=_standardize_tokyo_surge_depth,
        scale=flood_area.CELL_AREA, display_depth_field="h_tokyo_surge",
        cache_variant=_TOKYO_BAY_CACHE_VARIANT,
    )


def _make_storm_surge_rank_sql() -> str:
    height = "A49_003"
    sql = "CASE "
    sql += f'WHEN "{height}" IS NULL THEN 0 '
    sql += f'WHEN "{height}" IN (0, \'0\', \'0.0\') THEN 0 '
    for category, depth in STORM_SURGE_DEPTHS.items():
        sql += f'WHEN "{height}" = \'{category}\' THEN {depth} '
    sql += "ELSE NULL END"
    return sql


def seamless2hmg_surge(
    surge_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    # extract intersected polygons to avoid clip intersect error
    surge_clipped = _clip_with_valid_geometries(surge_lyr, waku_lyr)

    # Handle when there is no cliped features
    if surge_clipped.featureCount() == 0:
        surge_mesh = _handle_zero_polygon_hazard(mesh_lyr, constants.field_surge)
        return surge_mesh

    _validate_layer_categories(
        surge_clipped, "高潮", "A49_003", STORM_SURGE_DEPTHS.keys()
    )

    # calculate surge rank according to height
    surge_value_field = "h_surge"
    surge_ranked = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": surge_clipped,
            "FIELD_NAME": surge_value_field,
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": _make_storm_surge_rank_sql(),
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    add_to_map(surge_ranked, f"seamless_{constants.field_surge}")

    sum_surface_mesh = _sum_surfaces_intersect_meshes(
        surge_ranked, mesh_lyr, constants.field_surge, surge_value_field
    )

    inland_calculated_mesh = _adjust_inland_score(
        sum_surface_mesh, constants.field_surge
    )

    return inland_calculated_mesh


def seamless2hmg_earthquake(
    earthquake_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    # extract intersected polygons to avoid clip intersect error
    earthquake_clipped = _clip_with_valid_geometries(earthquake_lyr, waku_lyr)

    # Handle when there is no cliped features
    if earthquake_clipped.featureCount() == 0:
        earthquake_mesh = _handle_zero_polygon_hazard(
            mesh_lyr, constants.field_earthquake
        )
        return earthquake_mesh

    add_to_map(earthquake_clipped, f"seamless_{constants.field_earthquake}")

    mean_centroids_mesh = _mean_mesh_centroid_values(
        earthquake_clipped, "T30_I60_PS", mesh_lyr, constants.field_earthquake
    )

    return mean_centroids_mesh


def seamless2hmg_slope(
    slope_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    # extract intersected polygons to avoid clip intersect error
    slope_clipped = _clip_with_valid_geometries(slope_lyr, waku_lyr)

    # Handle when there is no cliped features
    if slope_clipped.featureCount() == 0:
        slope_mesh = _handle_zero_polygon_hazard(mesh_lyr, constants.field_slope)
        return slope_mesh

    # G04d marks missing angles as "unknown". The mean ignores NULL values.
    slope_filtered = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": slope_clipped,
            "FIELD_NAME": "angle",
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": (
                "CASE WHEN lower(trim(to_string(\"G04d_010\"))) = 'unknown' "
                'THEN NULL ELSE "G04d_010" END'
            ),
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    add_to_map(slope_filtered, f"seamless_{constants.field_slope}")

    mean_centroids_mesh = _mean_mesh_centroid_values(
        slope_filtered, "angle", mesh_lyr, constants.field_slope
    )

    return mean_centroids_mesh


def seamless2hmg_refuge(
    refuge_lyr: QgsVectorLayer, mesh_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer
) -> QgsVectorLayer:
    # extract intersected polygons to avoid clip intersect error
    refuge_clipped = _clip_with_valid_geometries(refuge_lyr, waku_lyr)

    # Handle when there is no cliped features
    if refuge_clipped.featureCount() == 0:
        refuge_mesh = _handle_zero_polygon_hazard(mesh_lyr, constants.field_refuge)
        return refuge_mesh

    add_to_map(refuge_clipped, f"seamless_{constants.field_refuge}")

    mesh_count_refuge = processing.run(
        "native:countpointsinpolygon",
        {
            "POLYGONS": mesh_lyr,
            "POINTS": refuge_clipped,
            "WEIGHT": "",
            "CLASSFIELD": "",
            "FIELD": constants.field_refuge,
            "OUTPUT": "TEMPORARY_OUTPUT",
        },
    )["OUTPUT"]

    return mesh_count_refuge


def seamless2hmg_custom(
    custom_lyr: QgsVectorLayer,
    mesh_lyr: QgsVectorLayer,
    waku_lyr: QgsVectorLayer,
    custom_field: str,
    calc_method: str,
    seamless_field: str,
    adjust_inland_score_option: bool,
) -> QgsVectorLayer:
    # extract intersected polygons to avoid clip intersect error
    custom_clipped = _clip_with_valid_geometries(custom_lyr, waku_lyr)

    # Handle when there is no cliped features
    if custom_clipped.featureCount() == 0:
        custom_mesh = _handle_zero_polygon_hazard(mesh_lyr, custom_field)
        return custom_mesh

    add_to_map(custom_clipped, f"seamless_{custom_field}")

    custom_geom_type = custom_clipped.geometryType()

    # sum surfaces
    if calc_method == "sum_surfaces":
        if custom_geom_type != QgsWkbTypes.PolygonGeometry:
            error_message = "エラーが発生しました。\n\n"
            error_message += "追加災害のレイヤはポリゴンではありません。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        mesh_custom = _sum_surfaces_intersect_meshes(
            custom_clipped, mesh_lyr, custom_field
        )

    # csum surfaces x values
    if calc_method == "sum_surfaces_values":
        if custom_geom_type != QgsWkbTypes.PolygonGeometry:
            error_message = "エラーが発生しました。\n\n"
            error_message += "追加災害のレイヤはポリゴンではありません。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        # check if seamless_field is exists and if it is numeric
        field_index = custom_lyr.fields().indexFromName(seamless_field)
        if field_index == -1:
            error_message = "エラーが発生しました。\n\n"
            error_message += f"シームレスレイヤに「{seamless_field}」属性がありません。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        if not custom_lyr.fields()[field_index].isNumeric():
            error_message = "エラーが発生しました。\n\n"
            error_message += (
                f"シームレスレイヤの「{seamless_field}」属性に"
                "数値以外のデータが含まれています。"
            )
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        mesh_custom = _sum_surfaces_intersect_meshes(
            custom_clipped, mesh_lyr, custom_field, seamless_field
        )

    # centroid value means
    if calc_method == "centroid_value_mean":
        if custom_geom_type != QgsWkbTypes.PolygonGeometry:
            error_message = "エラーが発生しました。\n\n"
            error_message += "追加災害のレイヤはポリゴンではありません。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        if seamless_field == "":
            error_message = "エラーが発生しました。\n\n"
            error_message += "シームレス値属性名を指定してください。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        # check if seamless_field is exists and if it is numeric
        field_index = custom_lyr.fields().indexFromName(seamless_field)
        if field_index == -1:
            error_message = "エラーが発生しました。\n\n"
            error_message += f"シームレスレイヤに「{seamless_field}」属性がありません。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        if not custom_lyr.fields()[field_index].isNumeric():
            error_message = "エラーが発生しました。\n\n"
            error_message += (
                f"シームレスレイヤの「{seamless_field}」属性に"
                "数値以外のデータが含まれています。"
            )
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        mesh_custom = _mean_mesh_centroid_values(
            custom_clipped, seamless_field, mesh_lyr, custom_field
        )

    # count points in meshes
    if calc_method == "count_points":
        if custom_geom_type != QgsWkbTypes.PointGeometry:
            error_message = "エラーが発生しました。\n\n"
            error_message += "追加災害のレイヤはポイントではありません。"
            QMessageBox.information(None, "エラー", error_message)
            return mesh_lyr

        mesh_custom = processing.run(
            "native:countpointsinpolygon",
            {
                "POLYGONS": mesh_lyr,
                "POINTS": custom_clipped,
                "WEIGHT": "",
                "CLASSFIELD": "",
                "FIELD": custom_field,
                "OUTPUT": "TEMPORARY_OUTPUT",
            },
        )["OUTPUT"]

    if adjust_inland_score_option:
        mesh_custom = _adjust_inland_score(mesh_custom, custom_field)

    return mesh_custom


def seamless2hmg_landuse(landuse_lyr: QgsVectorLayer, waku_lyr: QgsVectorLayer) -> None:
    # clip seamless data only and add to map
    landuse_clipped = _clip_with_valid_geometries(landuse_lyr, waku_lyr)

    add_to_map(landuse_clipped, f"seamless_{constants.field_landuse}")
