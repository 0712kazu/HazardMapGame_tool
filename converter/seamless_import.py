"""Discover vector deliveries, skip matching payloads, and import independently."""

from collections import Counter
from contextlib import ExitStack, nullcontext
import json
from zipfile import ZipFile
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from typing import Optional

from osgeo import gdal, ogr
from qgis.PyQt.QtCore import QLockFile

from converter.job_progress import log_event, report
from converter.import_history import already_imported, imported_shapefiles, next_source_id, record_import
from converter.inundation_categories import (
    STORM_SURGE_DEPTHS, flood_depth_fields, tsunami_category_depths, validate_categories,
)
from converter.inundation_updates import last_feature_id, record_inundation_updates
from converter.vector_import import append_in_transaction, translate_to_gpkg
from converter.zip_delivery import (
    SIDECARS, archive_folder, archive_zip, extract_member, file_hash, list_members,
)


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
    variants: list = field(default_factory=list)
    warning: str = ""
    hazard: str = ""
    source_id: Optional[int] = None


@dataclass
class ImportResult:
    imported: int = 0
    skipped: int = 0
    errors: list = field(default_factory=list)
    cancelled: bool = False
    archived: int = 0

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
            elif product in ("A31", "A31A") and len(region) == 2 and int(region) >= 80:
                scope = f"管理主体コード {region}"
            elif len(region) == 4 and product in ("L03-B", "G04-D"):
                scope = f"1次メッシュ {region}"
            else:
                scope = ""
            return "国土数値情報", scope, int(year)
    return "", "", None


def _payload_digest(path):
    files = [path]
    if path.suffix.lower() == ".shp":
        sidecars = SIDECARS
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


@dataclass
class Delivery:
    archive: Optional[Path]
    items: list
    stamp: tuple = ()
    error: str = ""


def _stamp(path):
    stat = path.stat()
    return stat.st_size, stat.st_mtime_ns


def _excluded_sediment_line(hazard, path):
    if hazard == "土砂災害警戒区域" and re.fullmatch(
        r"A33-(?:[0-9]{2}|[0-9]{4})_[0-9]{2}Line\.(?:geojson|shp)", path.name.rsplit("\\", 1)[-1], re.I
    ):
        log_event(f"土砂災害の線データを対象外にしました　{path.name}")
        return True
    return False


def plan_inputs(root_directory, hazard, formats=(".shp", ".geojson"), *, cancelled=lambda: False):
    """Collect filenames for one review. No ZIP payloads are extracted here."""
    root = Path(root_directory).resolve()
    deliveries = []
    archives = sorted(p for p in root.iterdir() if p.is_file() and p.suffix.lower() == ".zip")
    for index, archive in enumerate(archives):
        report("ZIPの一覧を確認", index, len(archives), archive.name)
        if cancelled():
            return []
        delivery = Delivery(archive, [])
        deliveries.append(delivery)
        try:
            delivery.stamp = _stamp(archive)
            with ZipFile(archive) as z:
                variants = list_members(z, formats)
            variants = [v for v in variants if not _excluded_sediment_line(hazard, v[0].path)]
            if hazard == "洪水":
                # A31-30 is duration, not depth. Leave the original ZIP intact.
                count = len(variants)
                variants = [v for v in variants if not re.match(
                    r"^A31a?-30-(?:[0-9]{2}|[0-9]{4})_", v[0].path.name, re.I)]
                if len(variants) != count:
                    log_event(f"{archive.name}　浸水継続時間 {count - len(variants)}件は展開対象外")
            _, outer_region, outer_year = _metadata(archive, "")
            for choices in variants:
                path = Path(choices[0].path.name)
                provider, region, year = _metadata(path, archive.name)
                warning = ""
                if outer_year and year is not None and year != outer_year:
                    warning = f"ZIPは{outer_year}年度、内部は{year}年度。年度を入力してください。"
                    year = None
                if hazard == "洪水" and outer_region:
                    region = outer_region
                item = ImportSource(path, f"{archive.name} / {path.name}", "", provider,
                                    region, year,
                                    variants=choices, warning=warning, hazard=hazard)
                delivery.items.append(item)
            if not variants:
                delivery.error = "対象形式のファイルがありません。"
        except Exception as error:
            delivery.error = str(error)
    loose = []
    for path in _discover(root, formats):
        if cancelled():
            return []
        if _excluded_sediment_line(hazard, path):
            continue
        loose.append(ImportSource(path, path.name, _payload_digest(path), *_metadata(path, ""), hazard=hazard))
    if loose:
        deliveries.append(Delivery(None, loose))
    return deliveries


def _known_zip(receipt, destination, items):
    if not receipt.is_file() or not destination.is_file():
        return False
    try:
        saved = json.loads(receipt.read_text(encoding="utf-8"))
        return (isinstance(saved, list) and len(saved) == len(items)
                and all(isinstance(entry, list) and len(entry) == 3
                        and entry[:2] == [item.filename, item.year]
                        and isinstance(entry[2], str) and already_imported(destination, entry[2])
                        for entry, item in zip(saved, items)))
    except (OSError, ValueError):
        return False


def _save_receipt(receipt, items):
    receipt.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=receipt.parent) as tmp:
        saved = Path(tmp) / "done"
        saved.write_text(json.dumps([[i.filename, i.year, i.digest] for i in items]), encoding="utf-8")
        saved.replace(receipt)


_ALREADY_IMPORTED = object()


def _open_accepted(path, accepts, stack):
    """Keep only the accepted dataset open through validation, import and verification."""
    with ExitStack() as candidate:
        dataset = candidate.enter_context(_open_vector(path))
        layer = dataset.GetLayer()
        if layer is None or not (accepts(layer, path) if accepts else is_polygon(layer)):
            return None
        if layer.GetFeatureCount() == 0:
            raise ValueError("取り込める地物がありません。")
        # Acceptance checks may read features. Start subsequent scans at feature one.
        layer.ResetReading()
        stack.enter_context(candidate.pop_all())
        return dataset


def _select(item, z, folder, destination, accepts, previous_shp, stack):
    if z is None:
        if _payload_digest(item.path) != item.digest:
            raise ValueError("確認後に元ファイルが更新されました。選び直してください。")
        return _open_accepted(item.path, accepts, stack)
    # A prior version could import only the SHP in a dual-format delivery.
    # Verify its actual digest before preferring that existing history entry.
    extracted = {}
    variants = item.variants
    if len(variants) > 1 and variants[1].path.name.casefold() in previous_shp:
        shp = extract_member(z, variants[1], folder / "s")
        extracted[1] = shp
        digest = _payload_digest(shp)
        if already_imported(destination, digest):
            item.path, item.digest = shp, digest
            item.filename = f"{Path(z.filename).name} / {shp.name}"
            return _ALREADY_IMPORTED
    for i, member in enumerate(variants):
        path = extracted.get(i) or extract_member(z, member, folder / str(i))
        try:
            source = _open_accepted(path, accepts, stack)
            if source is None:
                if i + 1 < len(variants):
                    log_event(f"対象属性なし・別形式を確認　{item.filename}")
                continue
        except (ValueError, RuntimeError) as error:
            if i + 1 == len(variants):
                raise
            log_event(f"別形式を確認　{item.filename}　{error}")
            continue
        item.path, item.digest = path, _payload_digest(path)
        if i:
            item.filename = f"{Path(z.filename).name} / {path.name}"
        if len(variants) > 1:
            log_event(f"同名の別形式を除外　採用 {item.filename}")
        return source
    return None


def import_vectors(root_directory, destination, hazard, *, accepts=None, text_fields=None,
                   before_append=None, formats=(".shp", ".geojson"), review=None,
                   track_inundation=False, verify=None, deliveries=None, archive_dir=None,
                   progress=None, cancelled=lambda: False):
    destination = Path(destination).resolve()
    destination.parent.mkdir(parents=True, exist_ok=True)
    result = ImportResult()
    archive_dir = archive_folder(root_directory, archive_dir)
    if deliveries is None:
        deliveries = plan_inputs(root_directory, hazard, formats, cancelled=cancelled)
    if cancelled():
        result.cancelled = True
        return result
    items = [item for d in deliveries for item in d.items]
    if items and review is not None and not review(hazard, items):
        result.cancelled = True
        return result
    if not deliveries:
        result.add_error(f"{hazard}の対象データが見つかりません。")
        return result

    previous_shp = set()
    if any(len(i.variants) > 1 for i in items):
        previous_shp = imported_shapefiles(destination)

    zip_total = sum(d.archive is not None for d in deliveries)
    zip_done = done = 0

    def notify(current=""):
        if progress:
            progress(zip_done, zip_total, done, len(items), result, current)

    for delivery in deliveries:
        archive = delivery.archive
        name = archive.name if archive else "展開済みファイル"
        notify(name)
        offset = done
        try:
            if cancelled():
                result.cancelled = True
                break
            if delivery.error:
                raise ValueError(delivery.error)
            if any(i.warning and i.year is None for i in delivery.items):
                raise ValueError("ZIPと内部名の年度が異なります。公表年度を確認してください。")
            complete = True
            errors_before = len(result.errors)
            accepted_before = result.imported + result.skipped
            if archive:
                if _stamp(archive) != delivery.stamp:
                    raise ValueError("確認後にZIPが変更されました。")
                report("ZIPを照合", zip_done, zip_total, name)
                if cancelled():
                    result.cancelled = True
                    break
                digest = file_hash(archive)
                if cancelled():
                    result.cancelled = True
                    break
                receipt = destination.parent / "zip_records" / destination.stem / (digest + ".json")
            if archive and _known_zip(receipt, destination, delivery.items):
                result.skipped += len(delivery.items)
                log_event(f"ZIP展開省略　{name}　{len(delivery.items)}件")
            else:
                with TemporaryDirectory(dir=destination.parent, prefix="z-") as tmp, (
                        ZipFile(archive) if archive else nullcontext()) as z:
                    temporary = Path(tmp)
                    for index, item in enumerate(delivery.items):
                        if cancelled():
                            result.cancelled = True
                            break
                        notify(f"{item.year or '年度不明'} {item.region}　{item.filename}")
                        report("展開・入力確認" if archive else "入力を確認", done, len(items), item.filename)
                        if cancelled():
                            result.cancelled = True
                            break
                        try:
                            with ExitStack() as stack:
                                source = _select(item, z, temporary / str(index), destination,
                                                 accepts, previous_shp, stack)
                                if source is None:
                                    complete = False
                                    log_event(f"対象外　{item.filename}")
                                    continue
                                if item.path.suffix.lower() == ".shp":
                                    # A later ZIP in this batch can contain both formats.
                                    previous_shp.add(item.path.name.casefold())
                                if source is _ALREADY_IMPORTED or already_imported(destination, item.digest):
                                    result.skipped += 1
                                    log_event(f"重複スキップ　{item.filename}")
                                    continue
                                report("ファイルを取り込み", done, len(items), item.filename)
                                if (source.GetLayer().GetSpatialRef() is None and re.match(
                                        r"^G04-d-11_\d{4}-jgd(?:_|$)", item.path.stem, re.IGNORECASE)):
                                    item.source_crs = "EPSG:4612"
                                if cancelled():
                                    result.cancelled = True
                                    break
                                if track_inundation:
                                    _validate_inundation_source(source.GetLayer(), hazard)
                                if cancelled():
                                    result.cancelled = True
                                    break
                                imported = _commit(destination, source, item, hazard, temporary, text_fields,
                                                   before_append, track_inundation, verify)
                            if imported:
                                result.imported += 1
                                log_event(f"取り込み確定　{item.filename}")
                            else:
                                result.skipped += 1
                                log_event(f"重複スキップ　{item.filename}")
                        except Exception as error:
                            result.add_error(f"{item.filename}: {error}")
                            complete = False
                        finally:
                            if not result.cancelled:
                                done += 1
                if archive and complete and not cancelled() and not result.cancelled:
                    if _stamp(archive) != delivery.stamp:
                        raise ValueError("取り込み中にZIPが変更されました。原本を確認してください。")
                    _save_receipt(receipt, delivery.items)
            if cancelled() or result.cancelled:
                result.cancelled = True
                break
            if archive and archive_dir and complete:
                notify(name)
                years = {i.year for i in delivery.items}
                if len(years) != 1 or None in years or any(i.warning for i in delivery.items):
                    raise ValueError("年度不明または年度不一致のためZIPを入力側に残しました。")
                report("archive に移動", zip_done, zip_total, name)
                if not cancelled():
                    if archive_zip(archive, archive_dir, years.pop(), digest, cancelled):
                        result.archived += 1
            elif archive and not complete:
                log_event(f"未取込のファイルあり　原本を保持　{name}")
                if len(result.errors) == errors_before:
                    if result.imported + result.skipped == accepted_before:
                        result.add_error(f"{name} に{hazard}の対象データがありません。")
                    elif archive_dir or track_inundation:
                        result.add_error(f"{name} に対象外のファイルがあります。ZIPを入力側に残しました。")
        except Exception as error:
            result.add_error(f"{name}: {error}")
        if cancelled():
            result.cancelled = True
            break
        done = offset + len(delivery.items)
        zip_done += int(bool(archive))
        notify()
        report("入力の処理", done, len(items), name)
    if cancelled() or result.cancelled:
        result.cancelled = True
        notify()
    if not (result.imported or result.skipped or result.errors or result.cancelled):
        result.add_error(f"{hazard}の対象データが見つかりません。")
    return result
