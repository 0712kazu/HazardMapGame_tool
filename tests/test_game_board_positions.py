from unittest import TestCase
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from qgis.core import QgsRectangle
from qgis.PyQt.QtGui import QImage

from output.game_detail_images import DetailImageError, _position_cells, export_detail_images
from output.game_xyz_tiles import xyz_frame


def cell(position):
    row, column = divmod(position - 1, 7)
    return QgsRectangle(column * 1500, -(row + 1) * 1500, (column + 1) * 1500, -row * 1500)


class TestBoardPositions(TestCase):
    def test_sparse_ids_and_missing_corners_preserve_frame(self):
        board = _position_cells({98: cell(48), 16: cell(2), 60: cell(25),
                                 25: cell(8), 50: cell(42)})
        self.assertEqual(list(board), [2, 8, 25, 42, 48])
        for number in board:
            self.assertEqual(board[number], cell(number))
        self.assertEqual(xyz_frame(board), xyz_frame({1: cell(1), 49: cell(49)}))

    def test_zero_based_ids_and_interior_gap_do_not_shift_positions(self):
        board = _position_cells({i - 1: cell(i) for i in range(49, 0, -1) if i != 48})
        self.assertEqual(len(board), 48)
        self.assertNotIn(48, board)
        self.assertEqual(board[49], cell(49))

    def test_reject_ambiguous_or_invalid_cells(self):
        for cells in ({}, {1: cell(1), 2: cell(49), 3: cell(49)},
                      {1: cell(1), 2: cell(42)}, {1: cell(1), 2: cell(41)},
                      {1: cell(1), 2: cell(49), 3: QgsRectangle(33, -3500, 1533, -2000)}):
            with self.assertRaises(DetailImageError):
                _position_cells(cells)

    def test_missing_image_removed_only_on_success(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / 'detail'
            folder.mkdir()
            for filename in ('tile_48.webp', 'tile_48.png', 'other.png'):
                (folder / filename).write_bytes(b'old')
            board = {49: cell(49)}
            self.assertIsNone(export_detail_images(board, [], temp, lambda _: False))
            self.assertTrue((folder / 'tile_48.webp').exists())
            image = QImage(16, 16, QImage.Format_RGB32)
            image.fill(0)
            with patch('output.game_detail_images.render_background', return_value=image):
                export_detail_images(board, [], temp, lambda _: True)
            self.assertEqual({f.name for f in folder.iterdir()},
                             {'tile_49.webp', 'format.json', 'other.png'})
