"""Integration tests for documentary route interpretation."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

from center_catalog import active_catalog
from inventory_routes import OUTSIDE_INVENTORY
from observation_routes import evaluate
from route_fixtures import A, C, CASES, E1, E2, L, T1, T2, UNKNOWN, dispatch
from service import process
import store
from test_v07 import EXPECTED, EmptyOCR

ROOT=Path(__file__).resolve().parents[1]
ACTOR="Operador sintético"


class RouteTests(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory(dir=ROOT,prefix="v082-test-")
        self.addCleanup(folder.cleanup)
        self.database=Path(folder.name)/"guias.sqlite3"
        self.db=store.connect(self.database)
        self.addCleanup(lambda:self.db.close())

    def load(self, cases=CASES):
        return process(self.db,"sintetica.pdf",dispatch(cases),ACTOR,ocr=EmptyOCR())

    def view(self,lot):
        return store.review_snapshot(self.db,lot)

    def test_matriz_en_un_pdf_con_un_movimiento_por_guia(self):
        cases=CASES
        lot=self.load(cases)
        entries=list(self.view(lot)["entries"].values())
        self.assertEqual(len(entries),len(cases))
        for entry,case in zip(entries,cases,strict=True):
            with self.subTest(key=case.key):
                data=entry["data"]
                self.assertEqual(entry["movement"]["clase"],case.kind)
                if case.expected_origin:
                    self.assertEqual(data["origin"],case.expected_origin)
                if case.expected_dest:
                    self.assertEqual(data["dest"],case.expected_dest)
                if case.kind == UNKNOWN:
                    self.assertIn("patio",entry["alerts"])
                    self.assertFalse(entry["inventory_effects"])
                self.assertEqual((data["desc"],data["signed"],data["unit"]),("Boyas",3,"UN"))

    def test_ambiguedad_del_origen_y_contradiccion_con_evidencia(self):
        cases=[c for c in CASES if c.key in {"origen_duplicado","contradiccion_obs","contradiccion_fisica","centro_ilegible","lugar_emision"}]
        entries=list(self.view(self.load(cases))["entries"].values())
        rows={case.key:entry["data"] for case,entry in zip(cases,entries,strict=True)}
        duplicate=rows["origen_duplicado"]
        self.assertEqual(duplicate["documentary_location_readings"]["origin"],[E1,E2])
        self.assertIsNone(duplicate["origin"])
        conflict=rows["contradiccion_obs"]
        self.assertEqual((conflict["origin"],conflict["dest"],conflict["origin_raw"],conflict["dest_raw"]),(E1,None,E1,C))
        self.assertEqual({p["dest"] for p in conflict["route_observation"]["alternatives"]},{C,L})
        self.assertTrue(conflict["route_observation"]["observations"][0]["literal"].startswith("Observaciones"))
        physical=rows["contradiccion_fisica"]
        self.assertIsNone(physical["dest"])
        self.assertEqual(physical["shipping_dest_raw"],L)
        self.assertIsNone(rows["centro_ilegible"]["origin"])
        issued=rows["lugar_emision"]
        self.assertIsNone(issued["origin"])
        self.assertEqual(issued["emission_place_raw"],E1)

    def test_centros_similares_y_separacion_de_cifras(self):
        catalog=active_catalog()
        self.assertEqual(len(catalog.centers),6)
        for first,second,ocr in [(E1,E2,"Centr0 Isla Aurora2"),(T1,T2,"Centro Isla Robleda2")]:
            self.assertNotEqual(catalog.resolve(first)["id"],catalog.resolve(second)["id"])
            self.assertEqual(catalog.resolve(ocr)["id"],catalog.resolve(second)["id"])
        self.assertEqual(catalog.resolve("Centro Isla Robleda")["method"],"ambiguo")

    def test_relectura_ocr_de_centros_numerados(self):
        def tokens(text):
            return [[(part,28+i*33,420,30,15) for i,part in enumerate(text.split())]]
        literal="Observaciones: Desde Centro Isla Arora 2 hacia Patio Cardonal"
        header={"issuer":"000000035"}
        empty={"origin":None,"dest":None}
        found=evaluate(tokens(literal),header,empty,"sintetica.png",1,
                       reread=lambda _: "Desde Centro Isla Aurora 2 hacia Patio Cardonal")
        self.assertEqual((found["state"],found["final"]["origin"]),("propuesta",E2))
        mismatch=evaluate(tokens(literal),header,empty,"sintetica.png",1,
                          reread=lambda _: "Desde Centro Isla Aurora 1 hacia Patio Cardonal")
        self.assertEqual(mismatch["state"],"pendiente")
        self.assertNotIn("origin",mismatch["confirmed_endpoints"])

    def test_ocr_windows_de_rutas_en_guias_rasterizadas(self):
        from engine import WindowsOCR, page_inputs
        from inventory_routes import assess_movement
        from service import interpret

        keys={"desde_explicito","retiro_explicito","traslado_explicito","centro_numero_unido"}
        cases=[case for case in CASES if case.key in keys]
        ocr=WindowsOCR()
        for case,(page,image,_) in zip(cases,page_inputs("sintetica.pdf",dispatch(cases)),strict=True):
            with self.subTest(key=case.key):
                lines,preview=ocr.read_page(image)
                row,=interpret(ocr,lines,preview,"sintetica.png",page)[0]
                self.assertEqual((row["origin"],row["dest"],assess_movement(row)["clase"]),
                                 (case.expected_origin,case.expected_dest,case.kind))

    def test_zip_mixto_duplicado_y_excel_historico(self):
        keys={"entrada_cardonal","salida_centro","traslado_corto","centro_gestor","centro_centro","familia_numerada"}
        cases=[case for case in CASES if case.key in keys]
        pdf=dispatch(cases)
        buf=BytesIO()
        with ZipFile(buf,"w") as archive:
            archive.writestr("guias.pdf",pdf)
            archive.writestr("copia.pdf",pdf)
        lot=process(self.db,"mixto.zip",buf.getvalue(),ACTOR,ocr=EmptyOCR())
        view=self.view(lot)
        self.assertEqual(len(view["entries"]),6)
        self.assertEqual(sum(e["state"]==OUTSIDE_INVENTORY for e in view["entries"].values()),2)
        self.assertEqual(sum(e["state"]=="Requiere revisión" for e in view["entries"].values()),1)
        self.assertEqual(len(view["ready"]),3)
        store.approve_batch(self.db,lot,view["ready"],ACTOR,confirmed=True)
        rows=list(self.view(lot)["entries"].values())
        transfer=next(e for e in rows if e["movement"]["clase"]=="Traslado")
        self.assertEqual([(x["patio"],x["cantidad"]) for x in transfer["inventory_effects"]],[(C,-3),(L,3)])
        with closing(load_workbook(BytesIO(store.review_excel(rows)))) as book:
            sheet=list(book.active.values)
        self.assertEqual(sheet[0],EXPECTED)
        self.assertEqual(len(sheet),4)
        self.assertTrue(all(row[6]==3 for row in sheet[1:]))
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit WHERE action='archivo_repetido_omitido'").fetchone()[0],1)

    def test_no_precarga_extremo_valido_y_persiste_correccion(self):
        case=next(c for c in CASES if c.key=="familia_numerada")
        lot=self.load([case])
        app=AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=30)
        app.session_state["active-lot"]=lot
        with patch.dict(os.environ,{"GUIAS_DATA_DIR":str(self.database.parent)}):
            app.run()
            next(item for item in app.selectbox if item.label == "Patio").set_value("Cardonal")
            next(t for t in app.text_input if t.label=="Nombre").set_value(ACTOR).run()
            next(b for b in app.button if b.label=="No").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(next(t for t in app.text_input if t.label=="Destino").value,C)
            self.assertEqual(next(t for t in app.text_input if t.label=="Origen").value,"")
        rid,=self.view(lot)["entries"]
        before=self.view(lot)["entries"][rid]["row"]
        store.change(self.db,rid,before["version"],ACTOR,{"origin":T1},action="guardar")
        self.db.close()
        self.db=store.connect_existing(self.database)
        item=self.view(lot)["entries"][rid]
        self.assertEqual((item["data"]["origin"],item["data"]["dest"]),(T1,C))
        self.assertEqual(item["data"]["origin_raw"],case.origin)
        self.assertEqual(item["movement"]["clase"],"Entrada")
        self.assertNotIn("patio",item["alerts"])
        store.approve_batch(self.db,lot,self.view(lot)["ready"],ACTOR,confirmed=True)
        approved=self.view(lot)["entries"][rid]["row"]
        with self.assertRaises(ValueError):
            store.change(self.db,rid,approved["version"],ACTOR,{"origin":T2})
        self.assertEqual(json.loads(self.view(lot)["entries"][rid]["row"]["data"])["origin"],T1)
