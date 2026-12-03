"""Crear una base de desarrollo nueva sin reemplazar archivos."""
import os
from contextlib import closing
from local_data import configured_database
from store import connect

def initialize():
    database = configured_database()
    database.parent.mkdir(parents=True, exist_ok=True)
    if any(database.with_name(database.name + s).exists() for s in ("-wal", "-shm", "-journal")):
        raise FileExistsError("Hay archivos auxiliares. Revise la carpeta de datos.")
    fd = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.close(fd)
    with closing(connect(database)):
        pass
    return database

if __name__ == "__main__":
    print(initialize())
