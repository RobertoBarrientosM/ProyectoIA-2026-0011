"""Check that technical failures stay useful without copying operational data."""
import io
import logging
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import store
import technical_log
from local_data import ROOT
from service import process
from test_v07 import EmptyOCR, GOOD, synthetic_pdf


class TechnicalLogTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-log-")
        self.addCleanup(directory.cleanup)
        self.folder = Path(directory.name)
        self.original_handlers = technical_log.logger.handlers
        technical_log.logger.handlers = []
        self.addCleanup(self.restore_handlers)

    def restore_handlers(self):
        for handler in technical_log.logger.handlers:
            handler.close()
        technical_log.logger.handlers = self.original_handlers

    def log_text(self):
        return (self.folder / "logs" / "guias.log").read_text(encoding="utf8")

    def test_redacts_messages_and_keeps_sqlite_error_code(self):
        technical_log.configure(self.folder)
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        try:
            connection.execute("SELECT * FROM no_existe_secreto")
        except sqlite3.Error as exc:
            technical_log.failure(logging.ERROR, "sqlite.consulta", exc)
        self.assertIn("ERROR sqlite.consulta tipo=OperationalError codigo=1", self.log_text())
        self.assertNotIn("no_existe_secreto", self.log_text())
        self.assertIn("Z ERROR", self.log_text())

    def test_rotation_is_bounded_and_reconfiguration_is_idempotent(self):
        with patch.object(technical_log, "MAX_BYTES", 180):
            technical_log.configure(self.folder)
        technical_log.configure(self.folder)
        self.assertEqual(len(technical_log.logger.handlers), 1)
        for _ in range(20):
            technical_log.logger.info("soporte.control")
        self.assertEqual({path.name for path in (self.folder / "logs").iterdir()},
                         {"guias.log", "guias.log.1", "guias.log.2", "guias.log.3"})

    def test_missing_writable_log_falls_back_to_sanitized_console(self):
        (self.folder / "logs").touch()
        with redirect_stderr(io.StringIO()) as fallback:
            technical_log.configure(self.folder)
            technical_log.failure(logging.ERROR, "ocr.pagina", RuntimeError("contenido reservado"))
        self.assertIn("WARNING soporte.archivo_no_disponible", fallback.getvalue())
        self.assertIn("ERROR ocr.pagina", fallback.getvalue())
        self.assertNotIn("contenido reservado", fallback.getvalue())

    def test_ocr_failure_logs_type_and_preserves_existing_audit(self):
        technical_log.configure(self.folder)
        database = store.connect(self.folder / "guias.sqlite3")
        self.addCleanup(database.close)
        with patch("service.reliable_digital_page", return_value=False), \
                patch.object(EmptyOCR, "read_page", side_effect=RuntimeError("texto sintético reservado")):
            lot = process(database, "nombre-reservado.pdf", synthetic_pdf([GOOD]), "actor-reservado", ocr=EmptyOCR())
        log = self.log_text()
        self.assertIn("ERROR ocr.pagina tipo=RuntimeError", log)
        for content in ("texto sintético reservado", "nombre-reservado.pdf", "actor-reservado", lot):
            self.assertNotIn(content, log)
        event = database.execute("SELECT after_json FROM audit WHERE lot=? AND action='error'", (lot,)).fetchone()
        self.assertIn("texto sintético reservado", event[0])

    def test_export_failure_is_logged_and_reraised(self):
        technical_log.configure(self.folder)
        with patch("store.Workbook.save", side_effect=OSError("ruta reservada")):
            with self.assertRaises(OSError):
                store.review_excel([])
        self.assertIn("ERROR excel.serializacion tipo=OSError", self.log_text())
        self.assertNotIn("ruta reservada", self.log_text())
