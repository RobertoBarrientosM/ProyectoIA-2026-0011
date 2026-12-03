"""Regression tests for the viewer boundary. Browser interaction is checked separately."""
from contextlib import closing
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from inicializar import initialize
from service import process
from store import connect_existing, guide_page, review_snapshot
from test_v07 import synthetic_pdf
from test_v09 import ANA, page

ROOT = Path(__file__).resolve().parents[1]


class ViewerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-visor-")
        self.addCleanup(folder.cleanup)
        settings = patch.dict(os.environ, {"GUIAS_DATA_DIR": folder.name})
        settings.start()
        self.addCleanup(settings.stop)
        self.db = connect_existing(initialize())
        self.addCleanup(self.db.close)
        self.lot = process(
            self.db, "dos-paginas.pdf",
            synthetic_pdf([page(978201, material="Boyas"), page(978201, material="Contrapesos")]), ANA,
        )
        self.pages = self.db.execute(
            "SELECT id,image FROM pages WHERE lot=? ORDER BY number", (self.lot,)
        ).fetchall()

    def test_page_metadata_retains_guard_and_excludes_image(self):
        review = review_snapshot(self.db, self.lot)
        key, = review["groups"]
        group = review["groups"][key]
        row = guide_page(self.db, self.lot, key, group, self.pages[0]["id"], include_image=False)
        self.assertNotIn("image", row.keys())
        self.assertEqual(row["number"], 1)
        with self.assertRaisesRegex(ValueError, "no corresponde"):
            guide_page(self.db, self.lot, key, group, -1, include_image=False)

    def test_visible_viewer_sends_only_the_exact_selected_page(self):
        app = AppTest.from_file(str(ROOT/"app"/"app.py"), default_timeout=30)
        app.session_state["active-lot"] = self.lot
        app.session_state["requested-tab"] = "Cargar guías"
        app.run()
        self.assertFalse(app.exception)
        self.assertEqual(app.get("bidi_component"), [])
        baseline = self.db.execute("SELECT count(*) FROM audit").fetchone()[0]
        app.session_state["requested-tab"] = "Revisar pendientes"
        app.run()
        component, = app.get("bidi_component")
        self.assertEqual(component.proto.bytes,self.pages[0]["image"])
        selector = next(item for item in app.selectbox if item.label == "Página del documento")
        selector.set_value(self.pages[1]["id"]).run()
        self.assertFalse(app.exception)
        component, = app.get("bidi_component")
        self.assertEqual(component.proto.bytes,self.pages[1]["image"])
        self.assertNotEqual(self.pages[0]["image"],self.pages[1]["image"])
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit").fetchone()[0], baseline)
        self.assertEqual(self.db.execute("SELECT count(*) FROM records WHERE status='Pendiente'").fetchone()[0], 2)
