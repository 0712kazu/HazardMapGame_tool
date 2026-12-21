"""Discover vector deliveries, skip matching payloads, and import independently."""

from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Optional

from osgeo import gdal, ogr
from qgis.PyQt.QtCore import QLockFile

from converter.job_progress import log_event, report
from converter.import_history import already_imported, next_source_id, record_import
from converter.inundation_categories import (
    STORM_SURGE_DEPTHS, flood_depth_fields, tsunami_category_depths, validate_categories,
)
from converter.inundation_updates import last_feature_id, record_inundation_updates
from converter.vector_import import append_in_transaction, translate_to_gpkg
from hmg_utils import extract_sjis_zip


_PREFECTURES = (
    "北海道", "青森県", "岩手県", "宮城県", "秋田県", "山形県", "福島県", "茨城県", "栃木県", "群馬県",
    "埼玉県", "千葉県", "東京都", "神奈川県", "新潟県", "富山県", "石川県", "福井県", "山梨県", "長野県",
    "岐阜県", "静岡県", "愛知県", "三重県", "滋賀県", "京都府", "大阪府", "兵庫県", "奈良県", "和歌山県",
    "鳥取県", "島根県", "岡山県", "広島県", "山口県", "徳島県", "香川県", "愛媛県", "高知県", "福岡県",
    "佐賀県", "長崎県", "熊本県", "大分県", "宮崎県", "鹿児島県", "沖縄県",
)


@dataclass
class ImportSource:
    path: Path
    filename: str
    digest: str
    provider: str = ""
    region: str = ""
    year: Optional[int] = None
    source_crs: Optional[str] = None
    source_id: Optional[int] = None


@dataclass
class ImportResult:
    imported: int = 0
    skipped: int = 0
    errors: list = field(default_factory=list)
    cancelled: bool = False

    def add_error(self, message):
        self.errors.append(message)
        log_event(f"取り込みエラー　{message}")


def _metadata(path, archive):
    for name in (path.name, archive):
        # Some official ZIPs store Windows-style paths even when extracted on macOS.
        name = name.rsplit("\\", 1)[-1]
        # National J-SHIS probability maps use a reference year.
        quake = re.fullmatch(
            r"P-Y((?:19|20)[0-9]{2})-MAP-(?:MAX|AVR)-TTL_MTTL-SHAPE\.(?:shp|zip)", name, re.I
        )
        if quake:
            return "J-SHIS", "全国", int(quake.group(1))
        # River files put the inundation category before the year, unlike the ZIP name.
        match = re.match(
            r"^(A31a?)-\d{2}-(\d{4}|\d{2})_(\d{2})(?=[_.-]|[a-z0-9]{8}[_.-])",
            name, re.IGNORECASE,
        )
        if match is None:
            match = re.match(
                r"^(A(?:31[a-z]?|33|40|46(?:-a)?|48|49)|L03-b|G04-d)[-_](\d{4}|\d{2})(?=[_.-]|$)"
                r"(?:[_-](\d{2,4})(?!\d))?",
                name, re.IGNORECASE,
            )
        if match:
            product, year, region = match.groups()
            product = product.upper()
            region = region or ""
            if len(year) == 2:
                year = int(year) + (1900 if int(year) >= 70 else 2000)
            if len(region) == 2 and 1 <= int(region) <= len(_PREFECTURES):
                if product in ("A31", "A31A"):
                    scope = f"{_PREFECTURES[int(region) - 1]}（{region}）"
                else:
                    scope = f"都道府県コード {region}"
            elif len(region) == 4 and product in ("L03-B", "G04-D"):
                scope = f"1次メッシュ {region}"
            else:
                scope = ""
            return "国土数値情報", scope, int(year)
    return "", "", None


def _payload_digest(path):
    files = [path]
    if path.suffix.lower() == ".shp":
        sidecars = {".shx", ".dbf", ".prj", ".cpg", ".qpj"}
        files.extend(sorted((
            candidate for candidate in path.parent.iterdir()
            if candidate.is_file() and candidate.stem.casefold() == path.stem.casefold()
            and candidate.suffix.lower() in sidecars
        ), key=lambda candidate: candidate.suffix.lower()))
    digest = sha256()
    for component in files:
        digest.update(component.suffix.lower().encode("ascii"))
        payload = sha256()
        with component.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                payload.update(chunk)
                report()
        digest.update(payload.digest())
    return digest.hexdigest()


def _excluded_sediment_line(hazard, path):
    if hazard == "土砂災害警戒区域" and re.fullmatch(
        r"A33-(?:[0-9]{2}|[0-9]{4})_[0-9]{2}Line\.(?:geojson|shp)", path.name.rsplit("\\", 1)[-1], re.I
    ):
        log_event(f"土砂災害の線データを対象外にしました　{path.name}")
        return True
    return False


def _discover(folder, formats, exclude=None):
    preferred = {}
    for path in sorted(folder.rglob("*")):
        if exclude is not None and exclude in path.parents:
            continue
        suffix = path.suffix.lower()
        if suffix not in formats or not path.is_file():
            continue
        key = (path.parent, path.stem.casefold())
        if key not in preferred or suffix == ".geojson":
            preferred[key] = path
    return preferred.values()


def _open_vector(path):
    options = ["ENCODING=CP932"] if path.suffix.lower() == ".shp" else []
    source = gdal.OpenEx(str(path), gdal.OF_VECTOR, open_options=options)
    if source is None:
        raise ValueError("ベクターデータを開けません。")
    return source


def is_polygon(layer):
    return ogr.GT_Flatten(layer.GetGeomType()) in (
        ogr.wkbPolygon, ogr.wkbMultiPolygon, ogr.wkbUnknown,
    )


def _update_dataset(path):
    dataset = gdal.OpenEx(str(path), gdal.OF_VECTOR | gdal.OF_UPDATE)
    if dataset is None:
        raise ValueError(f"マスターを更新できません: {path.name}")
    return dataset


def _master_sql(layer, item, text_fields):
    """Attach provenance during translation, without a second pass over the master."""
    names = {field.GetName().casefold() for field in layer.schema}
    cast = text_fields(layer) if text_fields else set()
    columns = []
    for field in layer.schema:
        name = field.GetName()
        if name.casefold() in ("hmg_year", "hmg_source_id"):
            continue  # Always use the reviewed metadata and this master's own ID.
        quoted = '"' + name.replace('"', '""') + '"'
        if name.casefold() == "fid":
            alias = "source_fid"
            while alias in names:
                alias = "_" + alias
            quoted += f' AS "{alias}"'
        if name in cast:
            quoted = f'CAST({quoted} AS CHARACTER(32)) AS {quoted}'
        columns.append(quoted)
    year = "CAST(NULL AS INTEGER)" if item.year is None else str(int(item.year))
    columns.extend((f"{year} AS hmg_year", f"{item.source_id} AS hmg_source_id"))
    table = layer.GetName().replace('"', '""')
    return f'SELECT {", ".join(columns)} FROM "{table}"'


def _commit(destination, source, item, hazard, temporary, text_fields, before_append, track_inundation, verify):
    lock = QLockFile(str(destination) + ".import.lock")
    lock.setStaleLockTime(0)
    if not lock.tryLock():
        raise ValueError("このマスターは別の取り込み処理で使用されています。")
    try:
        if already_imported(destination, item.digest):
            return False
        item.source_id = next_source_id(destination)
        sql = _master_sql(source.GetLayer(), item, text_fields)
        if not destination.exists():
            # Build both data and history off to the side before publishing a new master.
            with TemporaryDirectory(dir=temporary) as directory:
                stage = Path(directory) / destination.name
                translate_to_gpkg(stage, source, destination.stem, hazard, sql=sql, source_crs=item.source_crs)
                with _update_dataset(stage) as target:
                    report("取り込み結果を検査")
                    if verify:
                        verify(source, target, destination.stem, None)
                    record_import(target, hazard, item)
                    if track_inundation:
                        record_inundation_updates(target, destination.stem, tokyo_surge=hazard == "高潮")
                stage.replace(destination)
            return True

        with _update_dataset(destination) as target:
            if target.StartTransaction() != ogr.OGRERR_NONE:
                raise ValueError("マスターの保存処理を開始できません。")
            try:
                previous_fid = last_feature_id(target, destination.stem) if track_inundation or verify else None
                if before_append:
                    before_append(target, item, source)
                append_in_transaction(target, source, destination.stem, hazard, sql=sql, source_crs=item.source_crs)
                report("取り込み結果を検査")
                if verify:
                    verify(source, target, destination.stem, previous_fid)
                record_import(target, hazard, item)
                if track_inundation:
                    record_inundation_updates(target, destination.stem, previous_fid, tokyo_surge=hazard == "高潮")
                if target.CommitTransaction() != ogr.OGRERR_NONE:
                    raise ValueError("マスターと取り込み記録を保存できません。")
            except Exception:
                target.RollbackTransaction()
                raise
        return True
    finally:
        lock.unlock()


def _validate_inundation_source(layer, hazard):
    """Check the complete file before any schema migration, import or history write."""
    fields = {f.GetName(): i for i, f in enumerate(layer.schema)}
    if hazard == "洪水":
        columns = list(flood_depth_fields(fields))
    else:
        name, depths = {"津波": ("A40_003", None), "高潮": ("A49_003", STORM_SURGE_DEPTHS)}[hazard]
        columns = [(f, depths, []) for f in fields if f.upper() == name]
    if not columns:
        raise ValueError(f"{hazard}の浸水区分フィールドが見つかりません。")

    # Scan each delivery once, retaining only counts of distinct labels.
    counts = {field: Counter() for field, _, _ in columns}
    checks = [(fields[f], [fields[g] for g in guards], counts[f]) for f, _, guards in columns]
    layer.ResetReading()
    try:
        count = layer.GetFeatureCount()
        for row, feature in enumerate(layer):
            if row % 2000 == 0:
                report("浸水区分を検査", row, count)
            for index, guards, counter in checks:
                if guards and any(feature.IsFieldSetAndNotNull(g) for g in guards):
                    continue
                counter[feature.GetField(index)] += 1
        report("浸水区分を検査", count, count)
    finally:
        layer.ResetReading()
    for field, depths, _ in columns:
        if hazard == "津波":
            tsunami_category_depths(counts[field])
        else:
            validate_categories(hazard, field, counts[field], depths)


def import_vectors(root_directory, destination, hazard, *, accepts=None, text_fields=None,
                   before_append=None, formats=(".shp", ".geojson"), review=None,
                   track_inundation=False, verify=None):
    root = Path(root_directory).resolve()
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = ImportResult()
    with TemporaryDirectory(dir=destination.parent) as directory:
        temporary = Path(directory)
        candidates = []
        pending_digests = set()
        folders = []
        archives = sorted(
            path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".zip"
        )
        for index, archive in enumerate(archives):
            report("ZIPを展開", index, len(archives), archive.name)
            extracted = temporary / str(index)
            extracted.mkdir()
            try:
                extract_sjis_zip(str(archive), str(extracted))
            except Exception as error:
                result.add_error(f"{archive.name}: {error}")
                continue
            folders.append((extracted, archive.name))
        if archives:
            report("ZIPを展開", len(archives), len(archives))
        for folder, archive in [*folders, (root, "")]:
            paths = [
                path for path in _discover(folder, formats, temporary if folder == root else None)
                if not _excluded_sediment_line(hazard, path)
            ]
            for index, path in enumerate(paths):
                filename = f"{archive} / {path.name}" if archive else path.name
                report("入力を確認", index, len(paths), filename)
                try:
                    digest = _payload_digest(path)
                    if digest in pending_digests or already_imported(destination, digest):
                        log_event(f"重複スキップ　{filename}")
                        result.skipped += 1
                        continue
                    with _open_vector(path) as source:
                        layer = source.GetLayer()
                        valid = layer is not None and (
                            accepts(layer, path) if accepts else is_polygon(layer)
                        )
                        crs = None
                        if valid and layer.GetFeatureCount() == 0:
                            raise ValueError("取り込める地物がありません。")
                        if (valid and layer.GetSpatialRef() is None and re.match(
                            r"^G04-d-11_\d{4}-jgd(?:_|$)", path.stem, re.IGNORECASE
                        )):
                            crs = "EPSG:4612"
                        layer = None
                    if valid:
                        provider, region, year = _metadata(path, archive)
                        candidates.append(ImportSource(path, filename, digest, provider, region, year, crs))
                        pending_digests.add(digest)
                except Exception as error:
                    result.add_error(f"{filename}: {error}")
            if paths:
                report("入力を確認", len(paths), len(paths))
        if not candidates and not (result.skipped or result.errors):
            result.add_error(f"{hazard}の対象データが見つかりません。")
        if candidates and review is not None and not review(hazard, candidates):
            result.cancelled = True
            return result

        for index, item in enumerate(candidates):
            report("ファイルを取り込み", index, len(candidates), item.filename)
            try:
                if _payload_digest(item.path) != item.digest:
                    raise ValueError("確認後に元ファイルが更新されました。選び直してください。")
                with _open_vector(item.path) as source:
                    if track_inundation:
                        _validate_inundation_source(source.GetLayer(), hazard)
                    imported = _commit(
                        destination, source, item, hazard, temporary, text_fields, before_append, track_inundation, verify,
                    )
                if imported:
                    log_event(f"取り込み確定　{item.filename}")
                    result.imported += 1
                else:
                    log_event(f"重複スキップ　{item.filename}")
                    result.skipped += 1
            except Exception as error:
                result.add_error(f"{item.filename}: {error}")
            report("ファイルを取り込み", index + 1, len(candidates), item.filename)
    return result
