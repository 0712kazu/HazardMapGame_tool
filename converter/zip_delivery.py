"""Inspect delivery names first. Materialize only the selected components of one ZIP."""
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from converter.job_progress import log_event, report


SIDECARS = {".dbf", ".shx", ".prj", ".cpg", ".qpj"}


def file_hash(path):
    h = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
            report()
    return h.hexdigest()


def _name(info):
    name = info.filename.replace("\\", "/")
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("cp932")
        except UnicodeError:
            pass
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or ":" in name:
        raise ValueError(f"ZIP内のパスが不正です: {name}")
    return path


@dataclass
class Member:
    path: PurePosixPath
    parts: list


def _delivery_key(parent, stem):
    """Group equivalent formats without merging distinct rivers or scenarios."""
    wrappers = {"shp", "geojson", "shapefile", "シェープファイル", "シェイプファイル"}
    scope = tuple(part.casefold() for part in parent.parts
                  if part.casefold().removesuffix("形式") not in wrappers)
    return scope, stem.casefold()


def list_members(z, formats):
    groups = defaultdict(dict)
    for info in z.infolist():
        if info.is_dir():
            continue
        path = _name(info)
        ext = path.suffix.lower()
        if ext not in formats and ext not in SIDECARS:
            continue
        siblings = groups[path.parent, path.stem.casefold()]
        if ext in siblings:
            raise ValueError(f"ZIP内の名前が重複しています: {path}")
        siblings[ext] = (path, info)
    choices = defaultdict(list)
    for (parent, stem), components in groups.items():
        for ext in formats:
            if ext not in components:
                continue
            path, info = components[ext]
            parts = [(ext, info)]
            if ext == ".shp":
                parts += [(s, components[s][1]) for s in sorted(SIDECARS & components.keys())]
            choices[_delivery_key(parent, stem)].append(Member(path, parts))
    result = []
    for variants in choices.values():
        variants.sort(key=lambda m: m.path.suffix.lower() != ".geojson")
        if len({m.path.suffix.lower() for m in variants}) != len(variants):
            raise ValueError(f"同名ファイルの区別ができません: {variants[0].path}")
        result.append(variants)
    return result


def extract_member(z, member, directory):
    directory.mkdir(parents=True)
    # Never use paths from the ZIP as extraction destinations. Only keep the
    # basename for readers that validate the official sheet or layer name.
    stem = member.path.stem
    if re.search(r'[<>:"/\\|?*\x00-\x1f]', stem) or stem.endswith((" ", ".")):
        raise ValueError(f"ファイル名を確認してください: {stem}")
    for suffix, info in member.parts:
        with z.open(info) as src, (directory / (stem + suffix)).open("xb") as dst:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                dst.write(block)
                report()
    return directory / (stem + member.parts[0][0])


def archive_folder(root, folder):
    if not folder:
        return None
    target = Path(folder).resolve()
    root = Path(root).resolve()
    if root == target or root in target.parents or target in root.parents:
        raise ValueError("archive は入力フォルダーの外に指定してください。")
    return target


def archive_zip(path, folder, year, digest, cancelled=lambda: False):
    """Publish without replacing a namesake, including across volumes."""
    if not year or year not in range(1900, 10000):
        raise ValueError("年度不明のためZIPを入力側に残しました。")
    if path.is_symlink():
        raise ValueError("リンクのZIPは移動できません。")
    dest = folder / str(year)
    archive_folder(path.parent, dest)
    dest.mkdir(parents=True, exist_ok=True)
    target = dest / path.name
    if target.exists():
        raise FileExistsError(f"同名のため移動せず入力側に残しました: {target}")
    with TemporaryDirectory(dir=dest, prefix="move-") as tmp:
        staged = Path(tmp) / "copy.zip"
        with path.open("rb") as src, staged.open("xb") as dst:
            for block in iter(lambda: src.read(1024 * 1024), b""):
                if cancelled():
                    return False
                dst.write(block)
                report()
            dst.flush()
            os.fsync(dst.fileno())
        if file_hash(staged) != digest:
            raise ValueError("ZIPコピーの内容が一致しません。")
        if cancelled():
            return False
        if os.name == "nt":
            staged.rename(target)  # Windows rename fails if the destination exists.
        else:
            os.link(staged, target)
    if file_hash(path) != digest or file_hash(target) != digest:
        raise ValueError("ZIPの移動前照合に失敗しました。元ファイルを残しました。")
    if cancelled():
        return False
    path.unlink()
    log_event(f"原本を移動　{path} → {target}")
    return True
