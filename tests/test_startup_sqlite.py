import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from store import DatabaseStartupError, connect, connect_existing


class ExistingDatabaseTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="guias-arranque-", dir=Path(__file__).resolve().parents[1])
        self.addCleanup(folder.cleanup)
        self.directory = Path(folder.name)
        self.path = self.directory / "guias.sqlite3"

    def test_missing_database_does_not_create_a_file(self):
        with self.assertRaisesRegex(DatabaseStartupError, "No se encontró la base existente"):
            connect_existing(self.path)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_missing_data_directory_is_not_created(self):
        missing = self.directory / "equivocada"
        with self.assertRaisesRegex(DatabaseStartupError, "No se encontró la base existente"):
            connect_existing(missing / self.path.name)
        self.assertFalse(missing.exists())

    def test_empty_file_remains_empty(self):
        self.path.touch()
        with self.assertRaisesRegex(DatabaseStartupError, "La base está vacía"):
            connect_existing(self.path)
        self.assertEqual(self.path.read_bytes(), b"")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_sqlite_without_tables_is_rejected_without_changes(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript("CREATE TABLE unrelated (id); DROP TABLE unrelated;")
        initial = self.path.read_bytes()
        with self.assertRaisesRegex(DatabaseStartupError, "No contiene las tablas"):
            connect_existing(self.path)
        self.assertEqual(self.path.read_bytes(), initial)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_file_that_is_not_sqlite_is_rejected_without_changes(self):
        initial = b"This is a text file, not a SQLite database."
        self.path.write_bytes(initial)
        with self.assertRaisesRegex(DatabaseStartupError, "No se pudo abrir o verificar"):
            connect_existing(self.path)
        self.assertEqual(self.path.read_bytes(), initial)

    def test_database_missing_a_required_table_is_rejected_without_repair(self):
        with closing(connect(self.path)) as db:
            db.execute("DROP TABLE excel_files")
        initial = self.path.read_bytes()
        with self.assertRaisesRegex(DatabaseStartupError, "no tiene el esquema esperado"):
            connect_existing(self.path)
        self.assertEqual(self.path.read_bytes(), initial)

    def test_database_missing_a_required_column_is_rejected_without_repair(self):
        with closing(connect(self.path)) as db:
            db.execute("ALTER TABLE records DROP COLUMN approved_by")
        initial = self.path.read_bytes()
        with self.assertRaisesRegex(DatabaseStartupError, "no tiene el esquema esperado"):
            connect_existing(self.path)
        self.assertEqual(self.path.read_bytes(), initial)

    def test_unexpected_triggers_are_rejected(self):
        with closing(connect(self.path)) as db:
            db.execute("CREATE TRIGGER fake_audit AFTER INSERT ON records BEGIN DELETE FROM audit; END")
        with self.assertRaisesRegex(DatabaseStartupError, "no tiene el esquema esperado"):
            connect_existing(self.path)

    def test_valid_preprovisioned_database_with_no_lots_opens(self):
        with closing(connect(self.path)):
            pass
        with closing(connect_existing(self.path)) as db:
            self.assertEqual(db.execute("PRAGMA foreign_keys").fetchone()[0], 1)
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            self.assertEqual(db.execute("SELECT count(*) FROM lots").fetchone()[0], 0)

    def test_committed_rows_in_wal_are_preserved_and_app_refuses_that_mode(self):
        with closing(connect(self.path)) as writer:
            writer.execute("PRAGMA journal_mode=WAL")
            writer.execute("PRAGMA wal_autocheckpoint=0")
            with writer:
                writer.execute("INSERT INTO lots(id, name) VALUES ('test', 'Lote de prueba')")
                writer.execute("INSERT INTO audit(lot, actor, action) VALUES ('test', 'Prueba', 'ejemplo')")
            self.assertGreater(self.path.with_name("guias.sqlite3-wal").stat().st_size, 0)
            with self.assertRaisesRegex(DatabaseStartupError, "diario DELETE"):
                connect_existing(self.path)
            with closing(sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)) as reader:
                self.assertEqual(reader.execute("SELECT name FROM lots").fetchone()[0], "Lote de prueba")
                self.assertEqual(reader.execute("SELECT action FROM audit").fetchone()[0], "ejemplo")

    def test_app_stops_on_invalid_path_without_rendering_workflow(self):
        app_path = Path(__file__).resolve().parents[1] / "app" / "app.py"
        with patch.dict(os.environ, {"GUIAS_DATA_DIR": str(self.directory)}):
            app = AppTest.from_file(str(app_path), default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.tabs)
        self.assertIn("No se encontró la base existente", app.error[0].value)
        self.assertFalse(self.path.exists())

    def test_app_stops_on_empty_config_without_fallback(self):
        app_path = Path(__file__).resolve().parents[1] / "app" / "app.py"
        with patch.dict(os.environ, {"GUIAS_DATA_DIR": "   "}):
            app = AppTest.from_file(str(app_path), default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.tabs)
        self.assertIn("GUIAS_DATA_DIR está vacío", app.error[0].value)

    def test_app_opens_configured_base_without_trial_metadata(self):
        with closing(connect(self.path)):
            pass
        app_path = Path(__file__).resolve().parents[1] / "app" / "app.py"
        with patch.dict(os.environ, {"GUIAS_DATA_DIR": str(self.directory)}):
            app = AppTest.from_file(str(app_path), default_timeout=15).run()
        self.assertFalse(app.error)
        self.assertFalse(app.exception)
        self.assertEqual([tab.label for tab in app.tabs],
                         ["Cargar guías", "Revisar pendientes (0)", "Descargar Excel", "Buscar guías"])


