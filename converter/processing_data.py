"""Explicit publication of portable processing data. Readers never open a master."""
from contextlib import closing
from functools import partial
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic
from zipfile import ZIP_DEFLATED, ZipFile

from qgis.core import (
    QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsFeatureRequest,
    QgsField, QgsFields, QgsMemoryProviderUtils, QgsProcessingFeedback, QgsProject,
    QgsVectorLayer,
)
from qgis.PyQt.QtCore import QLockFile, QMetaType

import constants as c
from converter import flood_area
from converter.job_progress import log_event, report
from converter.publication import Publication, checkpoint, reusable
from converter.inundation_updates import tokyo_bay_extent
from converter.landuse import LanduseTiles, landuse_category_field, landuse_master_path
from converter.sediment_tiles import SedimentTiles

SOURCES = {
    "a31": ("洪水", c.SEAMLESS_FILE_FLOOD),
    "a40": ("津波", c.SEAMLESS_FILE_TSUNAMI),
    "a49": ("高潮・東京湾補完", c.SEAMLESS_FILE_SURGE),
    "a33": ("土砂災害", c.SEAMLESS_FILE_SEDIMENTS),
    "l03": ("土地利用", c.SEAMLESS_FILE_LANDUSE_2021),
    "g04": ("傾斜度", c.SEAMLESS_FILE_SLOPE),
    "b01": ("地震", c.SEAMLESS_FILE_EARTHQUAKE),
    "a46": ("地すべり", c.SEAMLESS_FILE_LANDSLIP),
    "a48": ("災害危険区域", c.SEAMLESS_FILE_DISASTER),
    "city": ("市区町村", c.SEAMLESS_FILE_CITIES),
}
COPIES = {"city", "a46", "a48"}
ATTRIBUTES = {"g04": ("G04d_010",), "b01": ("T30_I60_PS",), "a49": ("A49_002", "A49_003")}
VERSION = 1


def folder(value):
    if not value or not Path(value).is_absolute() or not Path(value).is_dir():
        raise ValueError(f"保存先が見つかりません。フォルダーを指定してください。\n{value}")
    return Path(value).resolve()


def sources(master):
    root = folder(master)
    paths = {key: root / filename for key, (_, filename) in SOURCES.items()}
    paths["l03"] = landuse_master_path(root)
    return {key: path for key, path in paths.items() if path.is_file()}


def _stamp(path):
    stat = path.stat()
    wal = Path(str(path) + "-wal")
    return [path.name, stat.st_size, stat.st_mtime_ns,
            wal.stat().st_mtime_ns if wal.is_file() and wal.stat().st_size else None]


def _index(root, *, create=False):
    path = root / "index.json"
    if not path.exists():
        if create:
            return {"format": "HMG", "version": VERSION, "layers": {}}
        raise ValueError("処理用データがありません。作成済みのフォルダーを選ぶか、手動で作成してください。")
    data = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(data, dict) or data.get("format") != "HMG"
            or data.get("version") != VERSION or not isinstance(data.get("layers"), dict)):
        raise ValueError("処理用データの index.json を確認してください。")
    for key, layer in data["layers"].items():
        if (key not in SOURCES or not isinstance(layer, dict)
                or not isinstance(layer.get("files"), dict) or not layer.get("source")):
            raise ValueError("処理用データのレイヤー一覧が壊れています。")
        for tile, record in layer["files"].items():
            if (not isinstance(record, dict) or not isinstance(record.get("size"), int)
                    or (key in COPIES and tile != "")):
                raise ValueError("処理用データの区画情報が壊れています。")
            _file(root, key, tile)
    return data


def _file(root, key, tile):
    if key in COPIES:
        return root / (key + ("_c.csv" if key == "city" else "_c.gpkg"))
    x, y = map(int, tile.split("_"))
    return root / key / f"{key}_{x}_{y}_c.gpkg"


def readonly(uri, name):
    options = QgsVectorLayer.LayerOptions()
    options.forceReadOnly = True
    options.loadDefaultStyle = False
    return QgsVectorLayer(str(uri), name, "ogr", options)


def _layer(path, name):
    layer = readonly(f"{path}|layername={name}", name)
    if not layer.isValid():
        raise ValueError(f"処理用データを読み込めません。手動で更新してください。\n{path} ({name})")
    return layer


def _transform(source, target):
    return QgsCoordinateTransform(source, target, QgsProject.instance())


def _web():
    return QgsCoordinateReferenceSystem("EPSG:3857")


def _whole(source, features, columns):
    # Do not copy provider fid into an auto-numbered field in a different file.
    fields = QgsFields()
    for column in columns:
        i = source.fields().lookupField(column)
        if i < 0:
            raise ValueError(f"{source.name()} に {column} がありません。")
        fields.append(source.fields().at(i))
    fields.append(QgsField("origin_id", QMetaType.Type.LongLong))
    result = QgsMemoryProviderUtils.createMemoryLayer("source", fields, source.wkbType(), source.crs())
    rows = []
    for i, feature in enumerate(features):
        if i % 1000 == 0:
            report()
        if not feature.geometry().isGeosValid():
            continue
        row = QgsFeature(fields)
        row.setGeometry(feature.geometry())
        row.setAttributes([feature[column] for column in columns] + [feature.id()])
        rows.append(row)
    if rows and not result.dataProvider().addFeatures(rows)[0]:
        raise ValueError("元ポリゴンを保存できません。")
    result.updateExtents()
    return result


def _build(key, source, extent, features, polygons):
    from converter import seamless2hmg as hmg

    layers = []
    if polygons:
        layers.extend(polygons._build_tile(extent))
    if key in ATTRIBUTES or key == "l03":
        columns = (landuse_category_field(source),) if key == "l03" else ATTRIBUTES[key]
        layers.append(_whole(source, features, columns))
    if key in ("a31", "a40", "a49"):
        feedback = QgsProcessingFeedback()
        bay = tokyo_bay_extent(_web()).intersects(extent)
        if key == "a49":
            if bay:
                layers.extend(hmg._build_area_tile(source, extent,
                                                   hmg._standardize_tokyo_surge_depth, feedback))
        else:
            standardize = hmg._standardize_flood_depth if key == "a31" else hmg._standardize_tsunami_depth
            layers.extend(hmg._build_area_tile(source, extent, standardize, feedback))
            if key == "a40" and bay:
                filtered = partial(standardize, use_tokyo_surge=True)
                for layer in hmg._build_area_tile(source, extent, filtered, feedback):
                    layer.setName("bay_" + layer.name())
                    layers.append(layer)
    return layers


def _tiles(source, progress):
    transform = _transform(source.crs(), _web())
    keys = set()
    count = source.featureCount()
    for i, f in enumerate(source.getFeatures(QgsFeatureRequest().setNoAttributes())):
        if i % 1000 == 0:
            report("対象区画を特定", i, count)
            progress(0, 0)
        if f.hasGeometry() and not f.geometry().isEmpty():
            keys.update(k for k, _ in flood_area.tiles_for_extent(
                transform.transformBoundingBox(f.geometry().boundingBox())))
    report("対象区画を特定", count, count)
    return sorted(keys)


def _copy(source, target):
    if source.suffix == ".csv":
        copyfile(source, target)
    else:
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as src, \
                closing(sqlite3.connect(target)) as dst:
            src.backup(dst, pages=1024, progress=lambda _, left, total: report(
                "ファイルをコピー", total - left, total, source.name))


def _prepare(key, path, root, stage, old, progress, changed):
    stamp = _stamp(path)
    previous = old.get("files", {})
    manifest = {"source": stamp, "files": {}}
    if key in COPIES:
        existing = _file(root, key, "")
        if (old.get("source") == stamp and existing.is_file()
                and existing.stat().st_size == previous[""]["size"]):
            return old
        target = _file(stage, key, "")
        report("ファイルをコピー", 0, 1, path.name)
        target.unlink(missing_ok=True)
        _copy(path, target)
        changed.append("")
        report("ファイルをコピー", 1, 1, path.name)
        progress(1, 1)
        manifest["files"][""] = {"size": target.stat().st_size}
    else:
        source = readonly(path, key)
        if not source.isValid() or not source.crs().isValid():
            raise ValueError(f"マスターを開けません: {path.name}")
        polygons = {"a33": SedimentTiles, "l03": LanduseTiles}.get(key)
        builder = polygons(source) if polygons else None
        to_source = _transform(_web(), source.crs())
        keys = _tiles(source, progress)
        (stage / key).mkdir(exist_ok=True)
        for i, (x, y) in enumerate(keys):
            tile = f"{x}_{y}"
            started = monotonic()
            tag = f"{SOURCES[key][0]} [{i + 1}/{len(keys)}] {tile}"
            log_event(f"{tag} 開始")
            report("区画を作成・更新", i, len(keys), tile)
            progress(i, len(keys))
            extent = flood_area.tile_extent(x, y)
            request = QgsFeatureRequest().setFilterRect(to_source.transformBoundingBox(extent))
            request.setFlags(QgsFeatureRequest.ExactIntersect)
            # Compare the complete source features, including ID, even for a border tile.
            features = list(source.getFeatures(request))
            if not features:
                log_event(f"{tag} 対象なし {monotonic() - started:.2f}秒")
                continue
            digest = sha256(repr((source.crs().toWkt(), source.fields().names())).encode())
            for j, f in enumerate(sorted(features, key=lambda f: f.id())):
                if j % 2000 == 0:
                    report()
                digest.update(repr((f.id(), f.attributes())).encode())
                digest.update(bytes(f.geometry().asWkb()))
            signature = digest.hexdigest()
            existing = _file(root, key, tile)
            record = previous.get(tile, {})
            if (record.get("signature") == signature and existing.is_file()
                    and existing.stat().st_size == record["size"]):
                manifest["files"][tile] = record
                log_event(f"{tag} 確定済みを再利用 {monotonic() - started:.2f}秒")
                continue
            target = _file(stage, key, tile)
            changed.append(tile)
            if reusable(target, signature):
                manifest["files"][tile] = {"signature": signature, "size": target.stat().st_size}
                log_event(f"{tag} 一時保存済みを再利用 {monotonic() - started:.2f}秒")
                continue
            log_event(f"{tag} 作成中 {len(features):,}件")
            layers = _build(key, source, extent, features, builder)
            flood_area.save_cache(target, *layers, hazard=SOURCES[key][0])
            checkpoint(target, signature)
            manifest["files"][tile] = {"signature": signature, "size": target.stat().st_size}
            log_event(f"{tag} 一時保存完了 {monotonic() - started:.2f}秒　残り{len(keys) - i - 1}区画")
        report("区画を作成・更新", len(keys), len(keys))
        progress(len(keys), len(keys))
    if stamp != _stamp(path):
        raise ValueError(f"処理中にマスターが変更されました: {path.name}")
    return manifest


def publish(master, destination, keys, progress=lambda label, done, total: None):
    """Only called from explicit manual action. Publish one complete layer at a time."""
    root = folder(destination)
    if folder(master) == root:
        raise ValueError("マスターと処理用データには別々のフォルダーを選んでください。")
    paths = sources(master)
    lock = QLockFile(str(root / ".hmg.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise ValueError("処理用データの更新中、または保存先に書き込めません。")
    try:
        # A pending transaction must be resolved before any other index edit.
        for key in SOURCES:
            pending = Publication(root, key, _file, VERSION)
            if pending.journal.exists():
                pending.open()
                pending.recover()
        index = _index(root, create=True)
        counts = {}
        for key in keys:
            label = SOURCES[key][0]
            old = index["layers"].get(key, {})
            if key not in paths:
                raise ValueError(f"{label} のマスターがありません。")
            if (root / key).is_symlink():
                raise ValueError(f"保存先を確認してください: {root / key}")
            log_event(f"{label} マスター　{paths[key]}")
            progress(label, 0, 0)
            work = Publication(root, key, _file, VERSION)
            work.open()
            changed = []
            record = _prepare(key, paths[key], root, work.stage, old, partial(progress, label), changed)
            report("保存内容を確認")
            previous = old.get("files", {})
            for tile in changed:
                target = _file(root, key, tile)
                if target.exists() and tile not in previous:
                    raise ValueError(f"管理外の同名ファイルがあります: {target}")
                target.parent.mkdir(exist_ok=True)
            if changed or record != old:
                index["layers"][key] = record
                log_event(f"{label} 確定開始　作成・更新 {len(changed)}ファイル")
                work.commit(index, changed, previous.keys() - record["files"].keys())
                log_event(f"{label} 確定完了　作成・更新 {len(changed)}ファイル")
            else:
                log_event(f"{label} 変更なし")
            counts[label] = len(changed)
            work.cleanup()
        return counts
    finally:
        lock.unlock()


def export_zip(directory, destination, *, custom_name="", progress=lambda *_: None):
    """Save the published index and its files for ordinary use after extraction."""
    root = folder(directory)
    destination = Path(destination)
    if destination.suffix.lower() != ".zip":
        raise ValueError("拡張子が .zip の保存先を指定してください。")

    lock = QLockFile(str(root / ".hmg.lock"))
    lock.setStaleLockTime(0)
    if not lock.tryLock(0):
        raise ValueError("処理用データを更新中、またはZIPを書き出し中です。")
    try:
        if any((root / ("work-" + key) / "commit.json").exists() for key in SOURCES):
            raise ValueError("保存が未確定です。「処理用データを作成・更新」を再実行してください。")

        layers = _index(root)["layers"]
        index = root / "index.json"
        members = {index: index.stat().st_size}
        for key, layer in layers.items():
            for tile, record in layer["files"].items():
                members[_file(root, key, tile)] = record["size"]
        if custom_name:
            if "/" in custom_name or "\\" in custom_name or ":" in custom_name:
                raise ValueError("追加災害にはファイル名だけを指定してください。")
            custom = root / (custom_name if custom_name.endswith(".gpkg") else custom_name + ".gpkg")
            if custom.is_file() and custom not in members:
                members[custom] = custom.stat().st_size
        if len(members) == 1:
            raise ValueError("書き出せる処理用データがありません。")

        total = sum(members.values())
        done = 0
        with TemporaryDirectory(prefix=".hmg-zip-", dir=destination.parent) as work:
            pending = Path(work) / "data.zip"
            with ZipFile(pending, "w", ZIP_DEFLATED, compresslevel=1) as archive:
                for path, size in members.items():
                    name = path.relative_to(root).as_posix()
                    progress(done, total, name)
                    if path.resolve() != path or not path.is_file() or path.stat().st_size != size:
                        raise ValueError(f"処理用データが不足または破損しています。\n{name}")
                    stamp = _stamp(path)
                    if stamp[-1] is not None:
                        raise ValueError(f"編集中のデータがあります。編集を終了してください。\n{name}")
                    start = done
                    with path.open("rb") as source, archive.open(
                        name, "w", force_zip64=size >= 1_000_000_000
                    ) as member:
                        for block in iter(lambda: source.read(1024 * 1024), b""):
                            member.write(block)
                            done += len(block)
                            progress(done, total, name)
                    if done - start != size or _stamp(path) != stamp:
                        raise ValueError(f"書き出し中にデータが変更されました。\n{name}")
            pending.replace(destination)
    finally:
        lock.unlock()


class ProcessingData:
    """Read a published folder without consulting the master or creating tiles."""

    def __init__(self, directory):
        self.root = folder(directory)
        if any((self.root / ("work-" + key) / "commit.json").exists() for key in SOURCES):
            raise ValueError("保存確定が未完了です。作成した端末で「処理用データを作成・更新」を再実行してください。")
        if (self.root / ".hmg.lock").exists():
            raise ValueError("処理用データを更新中です。完了後に再試行してください。")
        self.layers = _index(self.root)["layers"]

    def _path(self, key, tile):
        path = _file(self.root, key, tile)
        if not path.is_file() or path.stat().st_size != self.layers[key]["files"][tile]["size"]:
            raise ValueError(f"{SOURCES[key][0]}の処理用データが不足または破損しています。"
                             f"コピーを確認するか手動で更新してください。\n{path.name}")
        return path

    def copied(self, key):
        return self._path(key, "") if key in self.layers else None

    def tiles(self, key, bounds):
        # The index describes a full scan. An absent entry means no source feature.
        if key not in self.layers:
            return
        for (x, y), extent in flood_area.tiles_for_extent(bounds):
            tile = f"{x}_{y}"
            if tile in self.layers[key]["files"]:
                yield extent, self._path(key, tile)

    def depths(self, key, bounds, bay=False):
        for extent, path in self.tiles(key, bounds):
            coastal = tokyo_bay_extent(_web()).intersects(extent)
            if key == "a49" and not coastal:
                continue
            prefix = "bay_" if key == "a40" and bay and coastal else ""
            yield extent, _layer(path, prefix + "flood_cells"), _layer(path, prefix + "flood_depth")

    def polygons(self, key, bounds, *, mask=False):
        name = {"a33": "sediment_polygons", "l03": "land_polygons"}[key] if mask else "source"
        result = None
        seen = set()
        for _, path in self.tiles(key, bounds):
            source = _layer(path, name)
            if result is None:
                result = QgsMemoryProviderUtils.createMemoryLayer(name, source.fields(),
                                                                  source.wkbType(), source.crs())
            rect = _transform(_web(), source.crs()).transformBoundingBox(bounds)
            rows = []
            for feature in source.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
                if not mask:
                    identifier = feature["origin_id"]
                    if identifier in seen:
                        continue
                    seen.add(identifier)
                row = QgsFeature(result.fields())
                row.setGeometry(feature.geometry())
                row.setAttributes(feature.attributes())
                rows.append(row)
            if rows and not result.dataProvider().addFeatures(rows)[0]:
                raise ValueError(f"{SOURCES[key][0]}の区画を読み込めません。")
        if result is None:
            result = QgsVectorLayer("Polygon?crs=EPSG:3857", name, "memory")
        result.updateExtents()
        return result


def status(master, destination):
    root = folder(destination)
    if folder(master) == root:
        raise ValueError("処理用データはマスターと別のフォルダーに保存してください。")
    index = _index(root, create=True)["layers"]
    states = {}
    for key, source in sources(master).items():
        old = index.get(key)
        stage = root / ("work-" + key)
        if (stage / "commit.json").exists():
            states[key] = "復旧して再開"
        elif (stage / "owner.json").exists():
            states[key] = "再開可能"
        elif not old:
            states[key] = "未作成"
        elif old["source"] != _stamp(source):
            states[key] = "更新候補"
        elif any(not _file(root, key, tile).is_file() or
                 _file(root, key, tile).stat().st_size != record["size"]
                 for tile, record in old["files"].items()):
            states[key] = "ファイル不足"
        else:
            states[key] = "作成済み"
    return states
