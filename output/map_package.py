"""Persist the layers needed to reopen a scored board in QGIS."""

from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from qgis.core import (
    QgsMapLayerStyle, QgsProject, QgsProviderRegistry, QgsVectorFileWriter, QgsVectorLayer,
)

from hmg_utils import is_hmg_layer


def _included(name):
    return name in ("mesh_score", "mesh", "waku") or name.startswith("seamless_")


def _open_layer(path, name):
    layer = QgsVectorLayer(f"{path}|layername={name}", name, "ogr")
    if not layer.isValid():
        raise ValueError(f"「{name}」をGeoPackageから読み込めません。")
    layer.setCustomProperty("hmg/managed", True)
    return layer


def _write_layer(path, name, source, *, first):
    options = QgsVectorFileWriter.SaveVectorOptions()
    options.driverName = "GPKG"
    options.layerName = name
    options.actionOnExistingFile = (
        QgsVectorFileWriter.CreateOrOverwriteFile if first
        else QgsVectorFileWriter.CreateOrOverwriteLayer
    )
    result = QgsVectorFileWriter.writeAsVectorFormatV3(
        source, str(path), QgsProject.instance().transformContext(), options,
    )
    if result[0] != QgsVectorFileWriter.NoError:
        raise ValueError(f"「{name}」を保存できません。\n{result[1]}")

    saved = _open_layer(path, name)
    style = QgsMapLayerStyle()
    style.readFromLayer(source)
    style.writeToLayer(saved)
    if hasattr(saved, "saveStyleToDatabaseV2"):
        _, error = saved.saveStyleToDatabaseV2("HMG", "", True, "")
    else:
        error = saved.saveStyleToDatabase("HMG", "", True, "")
    if error:
        raise ValueError(f"「{name}」の表示設定を保存できません。\n{error}")


def save_map_package(path, score):
    project = QgsProject.instance()
    path = Path(path).resolve()
    layers = {"mesh_score": score}
    providers = QgsProviderRegistry.instance()
    for layer in project.mapLayers().values():
        source_path = providers.decodeUri(layer.providerType(), layer.source()).get("path")
        if source_path and Path(source_path).suffix.lower() == ".gpkg" and Path(source_path).resolve() == path:
            raise ValueError("QGISで開いているGeoPackageです。別の名前で保存してください。")
        name = layer.name()
        if isinstance(layer, QgsVectorLayer) and _included(name) and is_hmg_layer(layer):
            layers.setdefault(name, layer)
    with TemporaryDirectory(dir=path.parent) as directory:
        staged = Path(directory) / path.name
        for index, (name, layer) in enumerate(layers.items()):
            _write_layer(staged, name, layer, first=index == 0)
        staged.replace(path)


def read_map_package(path):
    path = Path(path).resolve()
    with closing(sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)) as connection:
        names = [name for (name,) in connection.execute(
            "SELECT table_name FROM gpkg_contents WHERE data_type = 'features' ORDER BY table_name"
        ) if _included(name)]
    if "mesh_score" not in names:
        raise ValueError("このGeoPackageに点数付きメッシュがありません。")
    return {name: _open_layer(path, name) for name in names}
