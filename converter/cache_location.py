"""Shared storage for HMG processing tiles. Only the folder setting belongs in QGIS."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.core import QgsSettings


_KEY = "hazard_map_game_tool/cache_folder"


def selected_folder():
    return QgsSettings().value(_KEY, "", type=str)


def set_selected_folder(path):
    settings = QgsSettings()
    if path:
        settings.setValue(_KEY, path)
    else:
        settings.remove(_KEY)


def cache_root(master_folder):
    selected = selected_folder()
    parent = Path(selected).expanduser() if selected else Path(master_folder)
    if selected and (not parent.is_absolute() or not parent.is_dir()):
        # Never recreate a missing mount point on the internal disk.
        raise ValueError(f"キャッシュ保存先が見つかりません。接続または設定を確認してください。\n{parent}")
    return parent / "HMG_cache"


def check_cache_folder(master_folder):
    """Fail before importing a delivery if its cache cannot be written."""
    root = cache_root(master_folder)
    try:
        root.mkdir(exist_ok=True)
        with TemporaryDirectory(dir=root, prefix="t"):
            pass
    except OSError as error:
        raise ValueError(f"キャッシュ保存先に書き込めません。\n{root}\n{error}") from error


def tile_directory(source, category, variant=""):
    # Different master folders may contain identically named GeoPackages.
    path = Path(source).resolve()
    key = sha256(f"{path}\0{variant}".encode()).hexdigest()[:24]
    return cache_root(path.parent) / category / key
