"""Hazard Map Game plugin utility functions."""

import glob
import os
import subprocess
import zipfile
from osgeo import ogr

from qgis.core import (
    QgsProject,
    QgsCategorizedSymbolRenderer,
    QgsLayerTreeGroup,
    QgsVectorLayer,
    QgsCoordinateReferenceSystem,
    QgsRasterLayer,
    QgsFeatureRequest,
    QgsFillSymbol,
    QgsRendererCategory,
    QgsSingleSymbolRenderer,
    QgsPalLayerSettings,
    QgsTextBufferSettings,
    QgsTextFormat,
    QgsVectorLayerSimpleLabeling,
)
from qgis.PyQt.QtGui import QColor, QPainter
from qgis.utils import iface

from constants import HILLSHADE_OPACITY, RELIEF_OPACITY, STANDARD_MAP_MAX_ZOOM
from converter.mesh_score_classifier import get_color_from_range


HMG_FRAME_ID = "hmg/board-frame-id"


def unpack_zips_from_dir(target_dir: str, extracted_dir: str):
    """unpack all zip files in target_dir to extract_dir"""
    zips = [
        os.path.join(target_dir, f)
        for f in os.listdir(target_dir)
        if f.endswith(".zip")
    ]

    os.mkdir(extracted_dir)

    for zip_filename in zips:
        extract_sjis_zip(zip_filename, extracted_dir)


def get_shapefiles_from_dir(target_dir: str) -> list:
    """return a list of shapefiles path from target dir
    subfolders included"""
    shapefiles = []
    for root, dirs, files in os.walk(target_dir):
        shp_files = glob.glob(os.path.join(root, "*.shp"))
        shapefiles.extend(shp_files)
    return shapefiles


def extract_sjis_zip(src_zip: str, dest: str) -> None:
    """SJIS の zip ファイルをファイル名の文字化けを避けて展開する"""
    with zipfile.ZipFile(src_zip) as zfile:
        for info in zfile.infolist():
            _rename(info)
            zfile.extract(info, dest)


def _rename(info: zipfile.ZipInfo) -> None:
    """ヘルパー: `ZipInfo` の中身をデコードし直す"""
    LANG_ENC_FLAG = 0x800
    encoding = "utf-8" if info.flag_bits & LANG_ENC_FLAG else "cp437"
    try:
        info.filename = info.filename.encode(encoding).decode("cp932")
    except UnicodeDecodeError as e:
        # Wrong byte included in filename (eg: 0x91)
        print(f"Unable to decode {info.filename}\n{e}")


def add_vlayer_from_file(path: str, layername: str):
    """SAGAアルゴリズムの出力ファイルを一時ファイルにする時、OUTPUTがファイルパスなので、
    ファイルからベクタレイヤをQGISに追加する"""
    QgsProject.instance().addMapLayer(QgsVectorLayer(path, layername, "ogr"))


def geom_type_from_shp(input_shp: str) -> str:
    shapefile = ogr.Open(input_shp)
    layer = shapefile.GetLayer()

    for feature in layer:
        geometry = feature.GetGeometryRef()
        return geometry.GetGeometryName()


def merge_shapefiles(shapefiles: list, output_path: str, addfields="", add_data=False):
    """merge all shapefiles given in a file path list into a single geopackage file
    addfields option is fill with '-addfields' if desired. default NULL.
    """
    layer_name = os.path.splitext(os.path.basename(output_path))[0]

    if add_data:
        # add data to existing output geopackage file
        for shp in shapefiles:
            cmd = (
                f"ogr2ogr -lco ENCODING=cp932"
                f" -oo ENCODING=cp932 -nln {layer_name} -f GPKG"
                f" -append {addfields} -update -makevalid"
                f" {output_path} {shp}"
            )
            subprocess.run(
                cmd,
                shell=True,
                check=True,
            )
    else:
        # create new geopackage output
        cmd = (
            f"ogr2ogr -lco ENCODING=cp932 -oo ENCODING=cp932 -nln {layer_name} -f GPKG "
            f"-makevalid {output_path}"
            f" {shapefiles[0]}"
        )
        subprocess.run(
            cmd,
            shell=True,
            check=True,
        )

        for shp in shapefiles[1:]:
            cmd = (
                f"ogr2ogr -lco ENCODING=cp932"
                f" -oo ENCODING=cp932 -nln {layer_name} -f GPKG"
                f" -append {addfields} -update -makevalid"
                f" {output_path} {shp}"
            )
            subprocess.run(
                cmd,
                shell=True,
                check=True,
            )


def add_to_map(layer: QgsVectorLayer, layer_name: str) -> None:
    project = QgsProject.instance()
    for previous in project.mapLayersByName(layer_name):
        if previous.id() != layer.id() and previous.customProperty("hmg/managed", False):
            project.removeMapLayer(previous.id())
    layer.setName(layer_name)
    layer.setCustomProperty("hmg/managed", True)
    project.addMapLayer(layer)
    layer.setOpacity(0.5)


def remove_layer(layer_name: str) -> None:
    if QgsProject.instance().mapLayersByName(layer_name):
        remove_lyr = QgsProject.instance().mapLayersByName(layer_name)[0]
        QgsProject.instance().removeMapLayer(remove_lyr.id())


def set_map_canvas_to_webmercator():
    webmercator_crs = QgsCoordinateReferenceSystem("EPSG:3857")
    if iface.mapCanvas().mapSettings().destinationCrs() != webmercator_crs:
        iface.mapCanvas().setDestinationCrs(webmercator_crs)


def get_layer_orientation(layer: QgsVectorLayer) -> str:
    """return layer extent orientation"""
    rectangle = layer.extent()
    if rectangle.width() >= rectangle.height():
        return "landscape"
    else:
        return "portrait"


def create_xyz_basemap_layer(url: str, layer_name: str) -> QgsRasterLayer:
    max_zoom = STANDARD_MAP_MAX_ZOOM if layer_name == "basemap_standard" else 15
    uri = f"type=xyz&url={url}&zmax={max_zoom}&zmin=0&crs=EPSG3857"
    return QgsRasterLayer(uri, layer_name, "wms")


def add_xyz_basemap_layer(url: str, layer_name: str) -> QgsRasterLayer:
    """Add an XYZ layer to the project and layer tree."""
    xyz_layer = create_xyz_basemap_layer(url, layer_name)
    xyz_layer.setCustomProperty("hmg/managed", True)
    QgsProject.instance().addMapLayer(xyz_layer, False)
    QgsProject.instance().layerTreeRoot().addLayer(xyz_layer)
    return xyz_layer


_HAZARD_NAMES = {
    "flood": "洪水", "sediment": "土砂災害警戒区域", "slope": "傾斜度",
    "tsunami": "津波", "tokyo_surge": "東京湾の高潮（津波の補完）",
    "surge": "高潮", "landuse": "土地利用", "landslip": "地すべり",
    "disaster": "災害危険区域", "quake": "地震", "tornado": "竜巻",
    "refuge": "避難施設", "custom": "カスタム",
}
_BASEMAPS = {
    "basemap_hillshade": ("陰影図", "hillshademap"),
    "basemap_relief": ("色別標高図", "relief"),
    "basemap_standard": ("標準地図", "std"),
}
_BOARD_LAYERS = {"waku": "盤面の枠", "mesh": "作成時のメッシュ"}
_PDF_LAYERS = {"label_id": "マス番号", "label_score": "回答図の点数", "hazard_score": "回答図の色分け"}
_GROUPS = ("総合点・盤面", "災害別点数", "リスク値・土地利用", "背景地図", "PDF用の補助レイヤー")


def _hmg_layer_info(layer):
    name = layer.name()
    if name == "mesh_score_preview":
        return _GROUPS[1], layer.customProperty("hmg/preview-label", "点数プレビュー"), 0
    if name == "mesh_score":
        label = "総合点" if layer.customProperty("hmg/score-field", "") else "点数付きメッシュ"
        return _GROUPS[0], label, 0
    if name in _BOARD_LAYERS:
        return _GROUPS[0], _BOARD_LAYERS[name], 1 if name == "waku" else 2
    if name in _BASEMAPS:
        return _GROUPS[3], _BASEMAPS[name][0], list(_BASEMAPS).index(name)
    if name in _PDF_LAYERS or (name.startswith("label_") and layer.customProperty("hmg/managed", False)):
        return _GROUPS[4], _PDF_LAYERS.get(name, name), 0
    for prefix, group in (("mesh_score_", _GROUPS[1]), ("seamless_", _GROUPS[2])):
        if name.startswith(prefix):
            suffix = name[len(prefix):]
            if suffix in _HAZARD_NAMES or layer.customProperty("hmg/managed", False):
                return group, _HAZARD_NAMES.get(suffix, suffix), 0
    return None


def is_hmg_layer(layer):
    return _hmg_layer_info(layer) is not None


def ensure_hmg_basemaps():
    project = QgsProject.instance()
    for name, (_, endpoint) in _BASEMAPS.items():
        if not project.mapLayersByName(name):
            add_xyz_basemap_layer(
                f"https://cyberjapandata.gsi.go.jp/xyz/{endpoint}/{{z}}/{{x}}/{{y}}.png", name,
            )


def style_hmg_score_layer(layer, field, *, board=False):
    """Keep the base map visible below the board outlines and score labels."""
    symbol = QgsFillSymbol.createSimple({
        "style": "no", "outline_color": "#334155",
        "outline_width": "0.45" if board else "0.24",
        "outline_style": "dash" if board else "solid",
    })
    layer.setRenderer(QgsSingleSymbolRenderer(symbol))
    layer.setOpacity(1)
    layer.setLabelsEnabled(bool(field))
    layer.setCustomProperty("hmg/score-field", field or "")
    if field:
        settings = QgsPalLayerSettings()
        settings.fieldName = field
        text = QgsTextFormat()
        text.setSize(10)
        buffer = QgsTextBufferSettings()
        buffer.setEnabled(True)
        buffer.setSize(0.7)
        buffer.setColor(QColor("white"))
        text.setBuffer(buffer)
        settings.setFormat(text)
        layer.setLabeling(QgsVectorLayerSimpleLabeling(settings))
    layer.triggerRepaint()


def hmg_hazard_view(score, field):
    # Independent display layer. Recalculating its labels never edits the GeoPackage.
    view = score.materialize(QgsFeatureRequest())
    style_hmg_score_layer(view, f"t_{field}" if f"t_{field}" in score.fields().names() else None)
    return view


def style_hmg_rank_layer(layer, field, max_rank):
    style_hmg_score_layer(layer, field)
    categories = []
    for rank in range(max_rank + 1):
        properties = {"outline_color": "#334155", "outline_width": "0.24"}
        if rank == 0:
            properties["style"] = "no"
        else:
            properties["color"] = get_color_from_range(rank, max_rank)
        symbol = QgsFillSymbol.createSimple(properties)
        categories.append(QgsRendererCategory(rank, symbol, f"{rank}点"))
    layer.setRenderer(QgsCategorizedSymbolRenderer(field, categories))
    layer.triggerRepaint()


def configure_hmg_layer_tree():
    """Organize HMG layers and set the result's default visibility."""
    project = QgsProject.instance()
    root = project.layerTreeRoot()
    group = next((node for node in root.children()
                  if isinstance(node, QgsLayerTreeGroup) and node.name() == "HMG"), None)
    if group is None:
        group = root.insertGroup(0, "HMG")
    available = {name: [] for name in _GROUPS}
    for layer in project.mapLayers().values():
        node = root.findLayer(layer.id())
        if node is None:
            continue
        info = _hmg_layer_info(layer)
        if info is None:
            node.setItemVisibilityChecked(False)
            continue
        section, label, order = info
        available[section].append((order, label, layer))

    group_index = 0
    for section, layers in available.items():
        target = group.findGroup(section)
        if not layers and target is None:
            continue
        if target is None:
            target = group.insertGroup(group_index, section)
        elif group.children().index(target) != group_index:
            ordered = target.clone()
            group.insertChildNode(group_index, ordered)
            group.removeChildNode(target)
            target = ordered
        group_index += 1
        target.setItemVisibilityChecked(True)
        target.setExpanded(section == _GROUPS[0])
        for position, (_, label, layer) in enumerate(sorted(layers, key=lambda item: item[:2])):
            node = root.findLayer(layer.id())
            if node.parent() != target or target.children().index(node) != position:
                moved = node.clone()
                # Keep the layer registered while changing its location in the legend.
                node.setItemVisibilityChecked(False)
                target.insertChildNode(position, moved)
                node.parent().removeChildNode(node)
                node = moved
            node.setUseLayerName(False)
            node.setName(label)
            node.setExpanded(False)
            node.setItemVisibilityChecked(layer.name() in ("mesh_score", "waku", "basemap_standard", "basemap_hillshade"))

    group.setExpanded(True)
    group.setItemVisibilityChecked(True)
    for name in ("HMG｜点数・ラベル", "HMG｜リスク値", "HMG｜背景地図"):
        previous = root.findGroup(name)
        if previous is not None and not previous.children():
            previous.parent().removeChildNode(previous)
    for name, opacity in (("basemap_standard", 1.0), ("basemap_relief", RELIEF_OPACITY),
                          ("basemap_hillshade", HILLSHADE_OPACITY)):
        for layer in project.mapLayersByName(name):
            layer.setOpacity(opacity)
            if name == "basemap_hillshade":
                layer.setBlendMode(QPainter.CompositionMode.CompositionMode_Multiply)
            elif name == "basemap_relief":
                layer.setBlendMode(QPainter.CompositionMode.CompositionMode_SourceOver)
