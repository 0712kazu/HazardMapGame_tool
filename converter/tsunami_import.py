"""Preserve tsunami and storm surge classes, source IDs and verified publication years."""

from converter.seamless_import import import_vectors, is_polygon

COASTAL_EDITION_FIELD = "hmg_year"


def _accept_tsunami(layer, path):
    return is_polygon(layer) and any(field.GetName().lower() == "a40_003" for field in layer.schema)


def _coastal_sql(source, item):
    layer = source.GetLayer()
    fields = {field.GetName().lower(): field.GetName() for field in layer.schema}
    year_sql = str(item.year) if item.year is not None else "CAST(NULL AS INTEGER)"
    name = layer.GetName().replace('"', '""')
    columns = []
    for key, value in fields.items():
        if key == COASTAL_EDITION_FIELD:
            continue
        column = '"' + value.replace('"', '""') + '"'
        if key == "fid":
            # Public source IDs can repeat in another delivery.
            alias = "source_fid"
            while alias in fields:
                alias = "_" + alias
            column += f' AS "{alias}"'
        columns.append(column)
    columns.append(f"{year_sql} AS {COASTAL_EDITION_FIELD}")
    return f'SELECT {", ".join(columns)} FROM "{name}"'


def import_tsunami_files(root_directory, output_path, *, review=None):
    return import_vectors(
        root_directory, output_path, "津波", accepts=_accept_tsunami,
        source_sql=_coastal_sql, review=review, track_inundation=True,
    )


def _accept_surge(layer, path):
    return is_polygon(layer) and any(field.GetName().lower() == "a49_003" for field in layer.schema)


def import_surge_files(root_directory, output_path, *, review=None):
    return import_vectors(
        root_directory, output_path, "高潮", accepts=_accept_surge,
        source_sql=_coastal_sql, review=review, track_inundation=True,
    )
