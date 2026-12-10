"""Import flood-depth datasets and retain their source history."""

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


def import_flood_files(root_directory, output_path, *, review=None):
    return import_vectors(
        root_directory, output_path, "洪水", accepts=_accept_flood, review=review, track_inundation=True,
    )
