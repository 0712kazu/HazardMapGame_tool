"""Import flood-depth datasets and retain their source history."""

from contextlib import closing
from itertools import zip_longest
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

from osgeo import ogr

from converter.inundation_categories import (
    FLOOD_V1_FIELDS,
    FLOOD_V2_FIELDS,
    FLOOD_V2_LEGACY_FIELDS,
)
from converter.seamless_import import import_vectors, is_polygon

_DEPTH_FIELDS = {
    field.lower()
    for field in (*FLOOD_V1_FIELDS, *FLOOD_V2_FIELDS, *FLOOD_V2_LEGACY_FIELDS)
}


def _accept_flood(layer, path):
    fields = {field.GetName().lower() for field in layer.schema}
    return is_polygon(layer) and bool(_DEPTH_FIELDS.intersection(fields))


def _river_fields(layer):
    fields = {f.GetName().lower(): f.GetName() for f in layer.schema}
    # A31_101/201 without river attributes are legacy depth ranks.
    return [fields[key] for key in ("a31_101", "a31_201", "a31a_101", "a31a_201")
            if key in fields and (key.startswith("a31a") or
                                  any(key[:-1] + digit in fields for digit in "5678"))]


def _flood_sql(source, item):
    layer = source.GetLayer()
    codes = set(_river_fields(layer))
    codes.difference_update(f.GetName() for f in layer.schema if f.GetType() == ogr.OFTString)
    if not codes:
        return None
    columns = []
    for field in layer.schema:
        name = field.GetName()
        quoted = '"' + name.replace('"', '""') + '"'
        columns.append(f'CAST({quoted} AS CHARACTER(32)) AS {quoted}' if name in codes else quoted)
    table = layer.GetName().replace('"', '""')
    return f'SELECT {", ".join(columns)} FROM "{table}"'


def _backup_master(path):
    # A SQLite snapshot includes committed WAL pages. Keep it out of the history scan.
    directory = path.parent / "backup"
    directory.mkdir(exist_ok=True)
    with NamedTemporaryFile(dir=directory, prefix="a31-", suffix=".gpkg", delete=False) as f:
        backup = Path(f.name)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(backup)) as target:
                source.backup(target)
    except Exception:
        backup.unlink(missing_ok=True)
        raise


def _prepare_river_fields(target, item, source):
    path = Path(target.GetDescription())
    layer = target.GetLayerByName(path.stem)
    backed_up = False
    for name in _river_fields(source.GetLayer()):
        index = layer.GetLayerDefn().GetFieldIndex(name)
        if index < 0:
            continue
        field = layer.GetLayerDefn().GetFieldDefn(index)
        if field.GetType() == ogr.OFTString and (not field.GetWidth() or field.GetWidth() >= 10):
            continue
        if not backed_up:
            _backup_master(path)
            backed_up = True
        # The caller's transaction also covers the migration of the old ranks.
        text = ogr.FieldDefn(field.GetName(), ogr.OFTString)
        flags = ogr.ALTER_TYPE_FLAG | ogr.ALTER_WIDTH_PRECISION_FLAG
        if layer.AlterFieldDefn(index, text, flags) != ogr.OGRERR_NONE:
            raise ValueError(f"洪水の河川コード列 {name} を文字列に変更できません。")


def _verify_river_codes(source, target, layer_name, previous_fid):
    original = source.GetLayer()
    names = _river_fields(original)
    if not names:
        return
    saved = target.GetLayerByName(layer_name)
    for name in names:
        index = saved.GetLayerDefn().GetFieldIndex(name)
        if index < 0 or saved.GetLayerDefn().GetFieldDefn(index).GetType() != ogr.OFTString:
            raise ValueError(f"河川コード {name} の保存先が文字列型ではありません。")
    original.ResetReading()
    if previous_fid is not None:
        fid = saved.GetFIDColumn().replace('"', '""')
        if saved.SetAttributeFilter(f'"{fid}" > {int(previous_fid)}') != ogr.OGRERR_NONE:
            raise ValueError("追加した洪水データを照合できません。")
    try:
        for row, (before, after) in enumerate(zip_longest(original, saved), 1):
            if before is None or after is None:
                raise ValueError("河川コードの照合件数が一致しません。")
            for name in names:
                value = before.GetField(name)
                expected = None if value is None else str(value)
                actual = after.GetField(name)
                if expected != actual:
                    raise ValueError(f"河川コード {name} の{row}件目が一致しません。"
                                     f"入力 {expected!r}、保存 {actual!r}。取り込みを中止しました。")
    finally:
        saved.SetAttributeFilter(None)


def import_flood_files(root_directory, output_path, *, review=None):
    return import_vectors(
        root_directory, output_path, "洪水", accepts=_accept_flood, review=review, track_inundation=True,
        source_sql=_flood_sql, before_append=_prepare_river_fields, verify=_verify_river_codes,
    )
