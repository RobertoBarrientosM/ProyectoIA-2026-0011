"""Verify category handling with an external fictitious profile and documents."""
from contextlib import closing
import json
import shutil
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

from local_data import ROOT
from material_categories import category_names, category_options, classify_material, validate_active_catalog
from operator_actions import save_categories
from perfil import EXAMPLE, ProfileError, select_profile
from service import process
import store
from test_v07 import EXPECTED, EmptyOCR
from test_v081 import synthetic_dispatch

ACTOR = "Operador sintético"


class ProfileTests(unittest.TestCase):
    def test_operational_path_is_explicit_and_complete(self):
        self.assertEqual(select_profile(None, None), ("ensayo", EXAMPLE))
        for path in (None, "privado", str(EXAMPLE)):
            with self.subTest(path=path), self.assertRaises(ProfileError):
                select_profile("operacional", path)
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory)
            with self.assertRaisesRegex(ProfileError, "incompleto"):
                select_profile("operacional", str(outside))
            shutil.copytree(EXAMPLE, outside, dirs_exist_ok=True)
            self.assertEqual(select_profile("operacional", str(outside)), ("operacional", outside.resolve()))
            with patch("material_categories.CATALOG", outside / "categorias.json"), \
                    patch("material_categories.MODE", "operacional"):
                with self.assertRaisesRegex(ProfileError, "distinto del catálogo de ensayo"):
                    validate_active_catalog()

    def test_mixed_or_unknown_mode_is_rejected(self):
        for mode,directory in (("ensayo","privado"),("operacion",None),("",None)):
            with self.subTest(mode=mode), self.assertRaises(ProfileError):
                select_profile(mode,directory)


class CategoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT,prefix="ensayo-perfil-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        catalog = json.loads((EXAMPLE/"categorias.json").read_text(encoding="utf8"))
        catalog.update(version="prueba-perfil-externo", categoria_residual="Otros",
                       descripciones_residuales_verificables=[r"^(?:sillas?|muebles?)\b"],
                       terminos_ambiguos=[r"^mueble sin identificar\b"])
        catalog["reglas"].append({"id":"travesanos-ensayo","categoria":"Travesaños","activo":True,
                                  "patrones":[r"^(?:travesanos?|yugos?)\b"],"prioridad":150})
        self.path = self.folder/"categorias.json"
        self.path.write_text(json.dumps(catalog,ensure_ascii=False),encoding="utf8")
        self.enterContext(patch("material_categories.CATALOG",self.path))
        self.db = store.connect(self.folder/"guias.sqlite3")
        self.addCleanup(self.db.close)

    def test_external_catalog_supplies_options_and_recognition(self):
        self.assertEqual(category_options()[0],"Por clasificar")
        self.assertEqual(category_names(),{
            "Barandas","Bases","Bins","Boyas","Calzos","Conos","Contrapeso",
            "Flotadores","Pasillos","Postes","Travesaños","Otros"
        })
        for material, expected in (("Travesaño de acero","Travesaños"),("Yugo","Travesaños"),
                                   ("Boyas","Boyas"),("CONO DE MORTALIDAD","Conos")):
            with self.subTest(material=material):
                self.assertEqual(classify_material(material,identified_row=True)["category"],expected)

    def test_residual_distinguishes_identified_ambiguous_and_unknown(self):
        for material, identified, expected in (
            ("Silla plegable",True,"Otros"),
            ("Silla plegable",False,"Por clasificar"),
            ("Mueble sin identificar",True,"Por clasificar"),
            ("Otros",True,"Por clasificar"),
            ("Pieza sin equivalencia",True,"Por clasificar"),
            ("Travesaño",True,"Travesaños"),
        ):
            with self.subTest(material=material,identified=identified):
                self.assertEqual(classify_material(material,identified_row=identified)["category"],expected)

    def load(self, rows):
        return process(self.db,"ensayo-categorias.pdf",synthetic_dispatch(rows),ACTOR,ocr=EmptyOCR())

    def test_pdf_prefixes_residual_and_recognized_reach_excel(self):
        lot = self.load([("19999","Otros\nTravesaño",3,"UN"),("77001","Silla plegable",4,"UN"),
                         ("77002","Otros repuestos de taller",2,"UN")])
        snapshot = store.review_snapshot(self.db,lot)
        first,second,third = list(snapshot["entries"].values())
        self.assertEqual((first["data"]["desc_documental"],first["data"]["desc"],first["data"]["category"]),
                         ("Otros Travesaño","Travesaño","Travesaños"))
        self.assertEqual((second["data"]["desc"],second["data"]["category"]),("Silla plegable","Otros"))
        self.assertEqual((third["data"]["desc"],third["data"]["category"]),("Otros repuestos de taller","Por clasificar"))
        self.assertEqual(set(snapshot["ready"]), {first["row"]["id"],second["row"]["id"]})
        store.approve_batch(self.db,lot,snapshot["ready"],ACTOR,confirmed=True)
        with closing(store.connect_existing(self.folder/"guias.sqlite3")) as reopened:
            approved = store.review_snapshot(reopened,lot)["entries"].values()
            with closing(load_workbook(BytesIO(store.review_excel(approved)),read_only=True)) as book:
                header,*excel = list(book.active.values)
        self.assertEqual(header,EXPECTED)
        self.assertEqual([(row[3],row[4]) for row in excel],
                         [("Travesaños","Travesaño"),("Otros","Silla plegable")])

    def test_manual_residual_cannot_override_known_or_unknown_categories(self):
        lot = self.load([("77001","Boyas",3,"UN"),("77002","Pieza sin equivalencia",2,"UN")])
        for rid, entry in store.review_snapshot(self.db,lot)["entries"].items():
            with self.assertRaisesRegex(ValueError,"Usa Otros solo"):
                save_categories(self.db,lot,{rid:entry["row"]["version"]},{rid:"Otros"},ACTOR,confirmed=True)
            self.assertEqual(store.review_snapshot(self.db,lot)["entries"][rid]["data"]["category"],
                             entry["data"]["category"])

    def test_manual_verified_residual_preserves_name_and_pending_status(self):
        lot = self.load([("77001","Silla plegable",3,"UN")])
        rid, = store.review_snapshot(self.db,lot)["entries"]
        with self.db:
            raw = json.loads(self.db.execute("SELECT data FROM records WHERE id=?",(rid,)).fetchone()[0])
            raw.update(category="Por clasificar",category_status="desconocido")
            self.db.execute("UPDATE records SET data=? WHERE id=?",(json.dumps(raw),rid))
        version = store.review_snapshot(self.db,lot)["entries"][rid]["row"]["version"]
        self.assertEqual(save_categories(self.db,lot,{rid:version},{rid:"Otros"},ACTOR,confirmed=True),[rid])
        stored = self.db.execute("SELECT data,status FROM records WHERE id=?",(rid,)).fetchone()
        data = json.loads(stored["data"])
        self.assertEqual((stored["status"],data["desc"],data["category"],data["category_original"]),
                         ("Pendiente","Silla plegable","Otros","Por clasificar"))

    def test_review_no_exposes_active_category_choices(self):
        lot = self.load([("77001","Yugo",3,"UN")])
        with patch.dict("os.environ",{"GUIAS_DATA_DIR":str(self.folder)}):
            app = AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=30)
            app.session_state["active-lot"] = lot
            app.run()
            next(item for item in app.selectbox if item.label == "Patio").set_value("Cardonal")
            next(item for item in app.text_input if item.label == "Nombre").set_value(ACTOR).run()
            next(item for item in app.button if item.label == "No").click().run()
        self.assertFalse(app.exception)
        options = [json.loads(widget.proto.columns or "{}").get("Categoría", {}).get("type_config", {}).get("options", [])
                   for widget in app.dataframe]
        self.assertTrue(any({"Travesaños", "Otros"}.issubset(items) for items in options), options)
