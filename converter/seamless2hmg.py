from hashlib import sha256
from pathlib import Path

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
from converter.tsunami_import import TSUNAMI_EDITION_FIELD
from hmg_utils import add_to_map, remove_layer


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

    # intersect with mesh
    seamless_mesh_intersect = processing.run(
        "native:intersection",
        {
            "INPUT": seamless_dissolved,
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


def _standardize_tsunami_depth(layer, feedback):
    field = layer.fields().lookupField("A40_003")
    if field == -1:
        raise ValueError("津波の浸水区分フィールド「A40_003」が見つかりません。")
    edition = layer.fields().lookupField(TSUNAMI_EDITION_FIELD)
    records = [(feature, feature[field]) for feature in layer.getFeatures()]
    depths = tsunami_category_depths(None if label == NULL else label for _, label in records)
    standard = QgsVectorLayer(
        f"MultiPolygon?field=depth:double&field={TSUNAMI_EDITION_FIELD}:integer",
        "tsunami_depth", "memory",
    )
    standard.setCrs(layer.crs())
    features = []
    for record, category in records:
        if category == NULL:
            continue
        feature = QgsFeature(standard.fields())
        geometry = record.geometry()
        geometry.convertToMultiType()
        feature.setGeometry(geometry)
        feature.setAttributes([depths[category], record[edition] if edition >= 0 else NULL])
        features.append(feature)
    if features and not standard.dataProvider().addFeatures(features)[0]:
        raise ValueError("津波の浸水深レイヤーを作成できませんでした。")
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


def _area_weighted_hazard(
    history, waku_lyr, mesh_lyr, qgis_iface, *, field, hazard, standardize,
    edition_field=None, scale=1.0, display_depth_field="depth",
):
    message_bar = qgis_iface.messageBar()
    message_bar.clearWidgets()
    progress_message = message_bar.createMessage(hazard, "履歴から20m処理用データを準備しています")
    progress_bar = QProgressBar(progress_message)
    progress_bar.setRange(0, 0)
    progress_message.layout().addWidget(progress_bar)
    message_bar.pushWidget(progress_message)
    try:
        extent = QgsRectangle(waku_lyr.extent())
        extent.combineExtentWith(mesh_lyr.extent())
        extent = flood_area.aligned_extent(extent)
        revision = flood_area.history_revision(history)
        cache_file = None
        cached = None
        if revision is not None:
            key = sha256(repr((flood_area.CACHE_VERSION, revision, extent.toString())).encode()).hexdigest()
            profile = Path(QgsApplication.qgisSettingsDirPath())
            cache_file = profile / "hmg" / f"{field}_area" / f"{key}.gpkg"
            if cache_file.is_file():
                cached = flood_area.cached_layers(cache_file)

        feedback = QgsProcessingFeedback()
        if cached is None:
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
                    "Polygon?crs=EPSG:3857&field=depth:double", "empty_depth", "memory"
                )
            depths = flood_area.maximum_depth_areas(standardized, edition_field)
            cells = flood_area.volume_cells(depths, extent)
            if cache_file is not None:
                if flood_area.history_revision(history) != revision:
                    raise ValueError(f"{hazard}の履歴データが計算中に更新されました。リスク値を再計算してください。")
                flood_area.save_cache(cache_file, cells, depths)
                cached = flood_area.cached_layers(cache_file)
                if cached is None:
                    raise ValueError(f"保存した{hazard}の処理用データを読み込めませんでした。")
        if cached is not None:
            # Run both the initial calculation and recalculations on the
            # persisted GeoPackage so their risk values are reproducible.
            cells, depths = cached

        # Keep the PDF/map layer as actual depth polygons within the board.
        display_name = f"seamless_{field}"
        display = processing.run(
            "native:clip", {"INPUT": depths, "OVERLAY": waku_lyr, "OUTPUT": "TEMPORARY_OUTPUT"},
            feedback=feedback,
        )["OUTPUT"]
        if display_depth_field != "depth":
            display = processing.run(
                "native:renametablefield",
                {"INPUT": display, "FIELD": "depth", "NEW_NAME": display_depth_field,
                 "OUTPUT": "TEMPORARY_OUTPUT"},
                feedback=feedback,
            )["OUTPUT"]
        result = mesh_lyr.materialize(QgsFeatureRequest())
        provider = result.dataProvider()
        if result.fields().indexFromName(field) == -1:
            if not provider.addAttributes([QgsField(field, QMetaType.Type.Double)]):
                raise ValueError(f"{hazard}のリスク値フィールドを作成できませんでした。")
            result.updateFields()
        index = result.fields().indexFromName(field)
        values = flood_area.apportioned_depths(cells, result)
        if values and not provider.changeAttributeValues({fid: {index: value * scale} for fid, value in values.items()}):
            raise ValueError(f"{hazard}のリスク値を保存できませんでした。")
        result = _adjust_inland_score(result, field)
        if revision is not None and flood_area.history_revision(history) != revision:
            raise ValueError(f"{hazard}の履歴データが計算中に更新されました。リスク値を再計算してください。")
        remove_layer(display_name)
        add_to_map(display, display_name)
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
    # extract intersected polygons to avoid clip intersect error
    sediments_clipped = _clip_with_valid_geometries(sediments_lyr, waku_lyr)

    # Handle when there is no cliped features
    if sediments_clipped.featureCount() == 0:
        sediments_mesh = _handle_zero_polygon_hazard(
            mesh_lyr, constants.field_sediments
        )
        return sediments_mesh

    add_to_map(sediments_clipped, f"seamless_{constants.field_sediments}")

    sum_surface_mesh = _sum_surfaces_intersect_meshes(
        sediments_clipped, mesh_lyr, constants.field_sediments
    )
    inland_calculated_mesh = _adjust_inland_score(
        sum_surface_mesh, constants.field_sediments
    )

    return inland_calculated_mesh


def seamless2hmg_tsunami(
    tsunami_lyr: QgsVectorLayer,
    mesh_lyr: QgsVectorLayer,
    waku_lyr: QgsVectorLayer,
    qgis_iface: QgisInterface,
) -> QgsVectorLayer:
    return _area_weighted_hazard(
        tsunami_lyr, waku_lyr, mesh_lyr, qgis_iface,
        field=constants.field_tsunami, hazard="津波", standardize=_standardize_tsunami_depth,
        edition_field=TSUNAMI_EDITION_FIELD, scale=flood_area.CELL_AREA,
        display_depth_field="h_tsunami",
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

    # get only numeric values
    slope_filtered = processing.run(
        "native:fieldcalculator",
        {
            "INPUT": slope_clipped,
            "FIELD_NAME": "angle",
            "FIELD_TYPE": 0,
            "FIELD_LENGTH": 0,
            "FIELD_PRECISION": 0,
            "FORMULA": ' "G04d_010" ',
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
