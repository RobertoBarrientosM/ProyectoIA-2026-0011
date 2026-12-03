"""Optional local material-to-unit catalog. Exact normalized names only."""
import csv
import unicodedata


def material_key(value):
    return " ".join(unicodedata.normalize("NFKC", value or "").casefold().split())


def read_catalog(path):
    if not path.exists():
        return {}
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["Material", "Unidad"]:
            raise ValueError("El catálogo debe tener los encabezados Material,Unidad")
        catalog = {}
        for row in reader:
            key = material_key(row["Material"])
            unit = (row["Unidad"] or "").strip().upper()
            if not key or not unit or (key in catalog and catalog[key] != unit):
                raise ValueError(f"Material vacío o unidad en conflicto en la fila {reader.line_num}")
            catalog[key] = unit
        return catalog
