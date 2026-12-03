"""Run the local candidate and recover lots interrupted by a previous service instance."""
from contextlib import closing
import logging
import msvcrt
import os
import sqlite3
import sys

from local_data import ROOT, configured_database
from technical_log import configure, failure, logger


def main():
    if not os.environ.get("GUIAS_MODO"):
        raise SystemExit("Define GUIAS_MODO como ensayo u operacional. Consulta la guía de instalación.")
    try:
        from material_categories import validate_active_catalog
        from center_catalog import active_catalog

        validate_active_catalog()
        active_catalog()
    except (OSError, RuntimeError, ValueError, KeyError, ImportError) as exc:
        raise SystemExit("No se pudo validar el perfil. Revisa los catálogos y el entorno Python.") from None
    database = configured_database()
    if not database.is_file():
        raise SystemExit("Primero inicializa la SQLite exclusiva de v1.0 con inicializar.py.")
    # The operating system releases the lock on exit, including after a forced stop.
    with (database.parent / "servicio-v10.lock").open("a+b") as guard:
        guard.seek(0)
        try:
            msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("Esta SQLite ya tiene una instancia de Guías de Patios.") from None
        configure(database.parent)
        try:
            from store import connect_existing, recover_interrupted

            with closing(connect_existing(database)) as db:
                recover_interrupted(db)
        except (sqlite3.Error, ValueError, OSError, RuntimeError, KeyError, ImportError) as exc:
            failure(logging.ERROR, "inicio.almacen_o_dependencias", exc)
            raise SystemExit("No se pudo preparar la base local. Consulta el log técnico y el manual de diagnóstico.") from None
        logger.info("inicio.servicio")
        from streamlit.web.cli import main as run_streamlit

        sys.argv[:] = ["streamlit", "run", str(ROOT / "app" / "app.py"),
                       "--server.address", "127.0.0.1", "--server.port", "8509",
                       "--server.headless", "true", "--server.fileWatcherType", "none",
                       "--browser.gatherUsageStats", "false", "--client.showErrorDetails", "none"]
        run_streamlit()


if __name__ == "__main__":
    main()
