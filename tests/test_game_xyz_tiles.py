from qgis.core import QgsRectangle

from output.game_detail_images import publish_image_folders
from output.game_xyz_tiles import PREVIOUS_XYZ_FOLDERS, XYZ_ZOOM, xyz_addresses, xyz_extent, xyz_frame


def test_denbenjii_a1_frame_covers_the_expected_zoom_13_addresses():
    # The real board's northwest and southeast cells in Web Mercator.
    west, north = 15528473.822349254, 4268564.322269401
    board = {
        1: QgsRectangle(west, north - 1500, west + 1500, north),
        49: QgsRectangle(west + 9000, north - 10500, west + 10500, north - 9000),
    }
    frame = xyz_frame(board)
    assert frame.width() == 21025
    assert frame.height() == 14850
    assert XYZ_ZOOM == 13
    assert xyz_addresses(frame, XYZ_ZOOM) == [
        (x, y) for x in range(7269, 7274) for y in range(3222, 3227)
    ]


def test_xyz_rows_increase_southward():
    northwest = xyz_extent(13, 7270, 3223)
    south = xyz_extent(13, 7270, 3224)
    east = xyz_extent(13, 7271, 3223)
    assert abs(northwest.yMinimum() - south.yMaximum()) < 1e-7
    assert abs(northwest.xMaximum() - east.xMinimum()) < 1e-7


def test_xyz_publication_preserves_detail_and_retires_older_zoom_folders(tmp_path):
    destination = tmp_path / "output"
    for zoom in ("11", "12", "13", "14"):
        old_tiles = destination / zoom
        old_tiles.mkdir(parents=True)
        (old_tiles / "obsolete.png").write_bytes(b"old")
    detail = destination / "detail"
    detail.mkdir()
    (detail / "tile_1.png").write_bytes(b"detail")

    replacement = tmp_path / "new-tiles"
    replacement.mkdir()
    (replacement / "current.webp").write_bytes(b"new")
    publish_image_folders({str(XYZ_ZOOM): replacement}, destination, retire=PREVIOUS_XYZ_FOLDERS)

    assert (detail / "tile_1.png").read_bytes() == b"detail"
    assert {p.name for p in destination.iterdir()} == {"13", "detail"}
    assert not (destination / "13" / "obsolete.png").exists()
    assert (destination / "13" / "current.webp").read_bytes() == b"new"
