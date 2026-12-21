"""Check the lifetime of the dataset shared by source checks and master writes."""
from contextlib import closing, contextmanager
import json
import sqlite3
from unittest.mock import patch
from zipfile import ZipFile

from converter import seamless_import as si
from converter.flood_import import import_flood_files


def _payload(depth):
    return json.dumps({"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"A31_101": "0100010001", "A31_105": value},
         "geometry": {"type": "Polygon", "coordinates": [
             [[141, 42], [141.01, 42], [141.01, 42.01], [141, 42]]
         ]}} for value in [1, depth]
    ]})


@contextmanager
def _trace_opens():
    events = []
    original = si._open_vector

    @contextmanager
    def traced(path):
        events.append(("open", path.name))
        try:
            with original(path) as source:
                yield source
        finally:
            events.append(("close", path.name))

    with patch.object(si, "_open_vector", traced):
        yield events


def test_single_open_for_zip_and_loose_inputs(tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    a, b = "A31-10-21_0100010001.geojson", "A31-20-21_0100010001.geojson"
    with ZipFile(src / "A31-21_01_GML.zip", "w") as z:
        z.writestr(a, _payload(2))
    (src / b).write_text(_payload(3))
    with _trace_opens() as events:
        result = import_flood_files(src, master)
    assert not result.errors and result.imported == 2
    assert events == [("open", a), ("close", a), ("open", b), ("close", b)]
    with closing(sqlite3.connect(master)) as db:
        assert db.execute("SELECT A31_105 FROM a31_flood ORDER BY fid").fetchall() == [(1,), (2,), (1,), (3,)]
    with _trace_opens() as events:
        result = import_flood_files(src, master)
    assert result.skipped == 2 and not result.errors
    assert events == [("open", b), ("close", b)]


def test_rejected_and_invalid_input_release_source(tmp_path):
    src = tmp_path / "in"
    src.mkdir()
    master = tmp_path / "a31_flood.gpkg"
    path = src / "A31-10-21_0100010001.geojson"
    for content in [_payload(1).replace("A31_", "other_"), _payload(99), _payload(2)]:
        path.write_text(content)
        with _trace_opens() as events:
            result = import_flood_files(src, master)
        assert events == [("open", path.name), ("close", path.name)]
        if content == _payload(2):
            assert not result.errors and result.imported == 1
        else:
            assert result.errors and not master.exists()
