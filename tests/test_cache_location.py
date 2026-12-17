from unittest.mock import patch

import pytest

from converter import cache_location
from converter.cache_location import check_cache_folder, tile_directory


def test_default_and_custom_cache_paths(tmp_path):
    master = tmp_path / "master"
    master.mkdir()
    source = master / "a40_tsunami.gpkg"
    with patch.object(cache_location, "selected_folder", return_value=""):
        check_cache_folder(master)
        default = tile_directory(source, "tsunami")
        assert default.parent == master / "HMG_cache" / "tsunami"
    external = tmp_path / "区画 SSD"
    external.mkdir()
    with patch.object(cache_location, "selected_folder", return_value=str(external)):
        check_cache_folder(master)
        selected = tile_directory(source, "tsunami")
        assert selected.parent == external / "HMG_cache" / "tsunami"
        assert selected.name == default.name
        assert selected != tile_directory(source, "tsunami", "tokyo")
        assert selected != tile_directory(tmp_path / source.name, "tsunami")
        assert (master / "HMG_cache").is_dir()


def test_missing_cache_drive_does_not_fall_back_or_create_a_mount(tmp_path):
    missing = tmp_path / "offline"
    with patch.object(cache_location, "selected_folder", return_value=str(missing)):
        with pytest.raises(ValueError, match="キャッシュ保存先"):
            check_cache_folder(tmp_path)
    assert not missing.exists()
    assert not (tmp_path / "HMG_cache").exists()


def test_unwritable_cache_stops_before_import(tmp_path):
    (tmp_path / "HMG_cache").touch()
    with patch.object(cache_location, "selected_folder", return_value=str(tmp_path)):
        with pytest.raises(ValueError, match="書き込めません"):
            check_cache_folder(tmp_path)
