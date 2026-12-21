"""Preserve tsunami and storm surge classes, source IDs and verified publication years."""

from converter.seamless_import import import_vectors, is_polygon



def _accept_tsunami(layer, path):
    return is_polygon(layer) and any(field.GetName().lower() == "a40_003" for field in layer.schema)


def import_tsunami_files(root_directory, output_path, *, review=None, **options):
    return import_vectors(
        root_directory, output_path, "津波", accepts=_accept_tsunami,
        review=review, **options, track_inundation=True,
    )


def _accept_surge(layer, path):
    return is_polygon(layer) and any(field.GetName().lower() == "a49_003" for field in layer.schema)


def import_surge_files(root_directory, output_path, *, review=None, **options):
    return import_vectors(
        root_directory, output_path, "高潮", accepts=_accept_surge,
        review=review, **options, track_inundation=True,
    )
