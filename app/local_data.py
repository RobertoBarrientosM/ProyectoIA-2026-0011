"""Rutas de almacenamiento de la candidata local."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

def local_database(path):
    requested = Path(path)
    folder = requested.parent.resolve()
    if folder == ROOT or not folder.is_relative_to(ROOT):
        raise ValueError("La carpeta de datos debe resolver dentro de la candidata.")
    database = folder / requested.name
    for suffix in ("", "-wal", "-shm", "-journal"):
        target = database.with_name(database.name + suffix)
        if target.resolve() != target or (target.exists() and target.stat().st_nlink != 1):
            raise ValueError("La base y sus auxiliares deben ser archivos propios de la candidata.")
    return database

def configured_database():
    value = os.environ.get("GUIAS_DATA_DIR", "datos-v10")
    if not value.strip():
        raise ValueError("GUIAS_DATA_DIR está vacío. Indica la carpeta de desarrollo.")
    return local_database(ROOT / value / "guias.sqlite3")
