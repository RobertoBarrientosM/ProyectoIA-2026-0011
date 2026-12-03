"""v0.9 regression and deterministic races. All inputs are synthetic."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier, Event
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
import pymupdf
from streamlit.testing.v1 import AppTest

import store
from inicializar import initialize
from inventory_routes import DIRECT
from review_downloads import prepare_archived, prepare_review
from service import process
from test_v07 import EXPECTED, GOOD, EmptyOCR, synthetic_pdf
from work_session import ALL_LOTS, NO_PATIO, DeclaredName, lots_for_patio

ROOT = Path(__file__).resolve().parents[1]
ANA = DeclaredName("Ana ensayo", "Cardonal")
LUIS = DeclaredName("Luis ensayo", "Álvarez")
ELENA = DeclaredName("Elena ensayo", "Lavoz")


def page(folio, origin="Centro Ensayo", destination="Patio Cardonal", material="Boyas"):
    return str(folio), origin, destination, [(material, 4, "UN")]


def scanned(spec):
    with pymupdf.open(stream=synthetic_pdf([spec]), filetype="pdf") as doc:
        return doc[0].get_pixmap(dpi=200).tobytes("png")


def workbook_rows(payload):
    with closing(load_workbook(BytesIO(payload), read_only=True)) as book:
        rows = list(book.active.values)
    if rows[0] != EXPECTED:
        raise AssertionError("Cambió el contrato de Excel")
    return rows[1:]


class PilotTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-v09-")
        self.addCleanup(temp.cleanup)
        env = patch.dict(os.environ, {"GUIAS_DATA_DIR": temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.path = initialize()
        self.db = store.connect_existing(self.path)
        self.addCleanup(self.db.close)

    def load(self, folio, *specs, actor=ANA):
        return process(self.db, f"sintetica-{folio}.pdf",
                       synthetic_pdf(specs or [page(folio)]), actor, ocr=EmptyOCR())

    def simultaneous(self, *actions):
        barrier = Barrier(len(actions))

        def do(action):
            with closing(store.connect_existing(self.path)) as db:
                barrier.wait(timeout=10)
                return action(db)

        with ThreadPoolExecutor(max_workers=len(actions)) as pool:
            return [f.result(timeout=30) for f in [pool.submit(do, action) for action in actions]]

    def approve(self, lot, actor=ANA):
        return store.approve_batch(self.db, lot, store.review_snapshot(self.db, lot)["ready"], actor, confirmed=True)

    def session(self, actor, lot=None):
        app = AppTest.from_file(str(ROOT/"app"/"app.py"), default_timeout=35)
        if lot:
            app.session_state["active-lot"] = lot
        app.run()
        next(x for x in app.selectbox if x.label == "Patio").set_value(actor.patio)
        next(x for x in app.text_input if x.label == "Nombre").set_value(str(actor)).run()
        self.assertFalse(app.exception)
        return app

    def test_nombre_patio_independientes_y_filtros(self):
        lot = self.load(970901, page(970901, "Patio Cardonal", "Patio Álvarez"),
                        page(970902, "Centro Ensayo", "Patio Lavoz"))
        direct = self.load(970903, page(970903, "Centro Ensayo", "Vertedero Ensayo"))
        self.assertIn(lot, lots_for_patio(self.db, "Cardonal"))
        self.assertIn(lot, lots_for_patio(self.db, "Álvarez"))
        self.assertIn(lot, lots_for_patio(self.db, "Lavoz"))
        self.assertIn(direct, lots_for_patio(self.db, NO_PATIO))
        self.assertNotIn(direct, lots_for_patio(self.db, "Cardonal"))
        self.assertEqual(set(lots_for_patio(self.db, ALL_LOTS)), {lot, direct})
        self.assertEqual(next(iter(store.review_snapshot(self.db, direct)["entries"].values()))["movement"]["clase"], DIRECT)
        a, b = self.session(ANA, lot), self.session(LUIS)
        next(x for x in b.button if x.label == "Consultar lotes anteriores").click().run()
        scope = next(x for x in b.selectbox if x.label == "Filtrar lotes por")
        self.assertEqual(scope.value, "Álvarez")
        scope.set_value(ALL_LOTS).run()
        self.assertEqual(len(next(x for x in b.selectbox if x.label == "Lote anterior").options), 2)
        a.run()
        self.assertEqual(a.text_input(key="nombre").value, str(ANA))
        self.assertEqual(a.selectbox(key="patio").value, ANA.patio)
        self.assertNotIn("Nombre del operador", [widget.label for widget in a.text_input])

    def test_dos_cargas_ocr_rasterizadas_simultaneas(self):
        raster = [scanned(page(970910)), scanned(page(970911, "Centro Ensayo", "Patio Lavoz"))]
        def upload(index, actor):
            return lambda db: process(db, f"escaneo-{index}.png", raster[index], actor)
        a, b = self.simultaneous(upload(0, ANA), upload(1, LUIS))
        self.assertNotEqual(a, b)
        for lot, actor, documented_dest in ((a, ANA, "Patio Cardonal"), (b, LUIS, "Patio Lavoz")):
            entry, = store.review_snapshot(self.db, lot)["entries"].values()
            self.assertEqual(entry["data"]["dest"], documented_dest)
            self.assertEqual(entry["data"]["signed"], 4)
            record = self.db.execute("SELECT actor,time,after_json FROM audit WHERE lot=? AND action='carga'", (lot,)).fetchone()
            self.assertEqual(record["actor"], actor)
            self.assertTrue(record["time"])
            self.assertEqual(json.loads(record["after_json"])["contexto_operador"], {"patio": actor.patio, "resultado": "Registrado"})

    def test_dos_cargas_identicas_se_reservan_una_sola_vez(self):
        payload = synthetic_pdf([page(970921)])
        def upload(actor):
            def action(db):
                try:
                    return ("procesado", process(db, "identica.pdf", payload, actor, ocr=EmptyOCR()))
                except store.DuplicateUpload as exc:
                    return ("omitido", exc.lot)
            return action
        results = self.simultaneous(upload(ANA), upload(LUIS))
        self.assertEqual({status for status, _ in results}, {"procesado", "omitido"})
        self.assertEqual(len({lot for _, lot in results}), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM records").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM lots").fetchone()[0], 1)

    def test_tres_operadores_aprueban_movimientos_distintos(self):
        lots = [self.load(970930 + index) for index in range(3)]
        def approve(lot, actor):
            expected = store.review_snapshot(self.db, lot)["ready"]
            return lambda db: store.approve_batch(db, lot, expected, actor, confirmed=True)
        self.simultaneous(*(approve(lot, actor) for lot, actor in zip(lots, (ANA, LUIS, ELENA))))
        self.assertEqual([tuple(r) for r in self.db.execute("SELECT status,version FROM records ORDER BY id")],
                         [("Aprobado",2)] * 3)
        contexts = [json.loads(r[0])["contexto_operador"]["patio"] for r in self.db.execute(
                    "SELECT after_json FROM audit WHERE action='aprobar_masivo'")]
        self.assertCountEqual(contexts, [ANA.patio, LUIS.patio, ELENA.patio])

    def test_mismo_movimiento_rechaza_actualizacion_y_aprobacion_obsoletas(self):
        lot = self.load(970941)
        rid, = store.review_snapshot(self.db, lot)["entries"]
        def change(actor, qty):
            def apply(db):
                try:
                    store.change(db, rid, 1, actor, {"signed": qty}, quantity_confirmed=True)
                    return "guardado"
                except ValueError as exc:
                    self.assertIn("Recarga", str(exc))
                    return "conflicto"
            return apply
        self.assertCountEqual(self.simultaneous(change(ANA, 6), change(LUIS, 7)), ["guardado", "conflicto"])
        expected = store.review_snapshot(self.db, lot)["ready"]
        def approve(actor):
            def apply(db):
                try:
                    store.approve_batch(db, lot, expected, actor, confirmed=True)
                    return "confirmado"
                except ValueError:
                    return "conflicto"
            return apply
        self.assertCountEqual(self.simultaneous(approve(ANA), approve(LUIS)), ["confirmado", "conflicto"])
        saved = self.db.execute("SELECT * FROM records WHERE id=?", (rid,)).fetchone()
        self.assertEqual((saved["status"],saved["version"]), ("Aprobado",3))
        self.assertIn(json.loads(saved["data"])["signed"], (6,7))
        actions = [tuple(row) for row in self.db.execute("SELECT action,count(*) FROM audit WHERE record_id=? GROUP BY action", (rid,))]
        self.assertIn(("guardar",1), actions)
        self.assertIn(("aprobar_masivo",1), actions)

    def test_dos_vistas_de_la_guia_rechazan_accion_de_pantalla_desactualizada(self):
        lot = self.load(970946)
        a, b = self.session(ANA, lot), self.session(LUIS, lot)
        approve_a = next(x for x in a.button if x.label == "Sí")
        approve_b = next(x for x in b.button if x.label == "Sí")
        approve_a.click().run()
        approve_b.click().run()
        self.assertFalse(b.exception)
        self.assertTrue(any("cambió en otra sesión" in x.value for x in b.warning))
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit WHERE action='aprobar_guía'").fetchone()[0], 1)

    def test_excel_se_cierra_mientras_otra_sesion_aprueba(self):
        lot = self.load(970952, page(970952), page(970953))
        first, second = store.review_snapshot(self.db, lot)["entries"]
        approved_version = self.db.execute("SELECT version FROM records WHERE id=?", (first,)).fetchone()[0]
        store.change(self.db, first, approved_version, ANA, action="aprobar")
        reading, writing = Event(), Event()
        routine = store.review_snapshot
        def synchronized(db, *args, **kwargs):
            result = routine(db, *args, **kwargs)
            if db is self.db:
                reading.set()
                self.assertTrue(writing.wait(12))
            return result
        def approve_other():
            self.assertTrue(reading.wait(12))
            with closing(store.connect_existing(self.path)) as writer:
                writing.set()
                store.change(writer, second, 1, LUIS, action="aprobar")
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(approve_other)
            with patch("store.review_snapshot", side_effect=synchronized):
                closed = prepare_review(self.db, lot, ANA)
            future.result(timeout=20)
        self.assertTrue(closed.partial)
        self.assertEqual(len(workbook_rows(closed.deliver())), 1)
        self.assertEqual(len(workbook_rows(prepare_review(self.db,lot,LUIS).payload)), 2)
        requested = self.db.execute("SELECT actor,after_json FROM audit WHERE id=(SELECT max(id) FROM audit WHERE action='descarga_excel_revision')").fetchone()
        self.assertEqual(requested["actor"], ANA)
        metadata=json.loads(requested["after_json"])
        self.assertEqual(metadata["sha256"],closed.sha256)
        self.assertEqual(metadata["contexto_operador"]["patio"],"Cardonal")

    def test_cantidad_invalida_queda_fuera_y_excel_archivado_permanece(self):
        lot = self.load(970960, page(970960), page(970961))
        self.approve(lot)
        payload,_ = store.export_xlsx(self.db,lot,actor=ANA)
        eid = self.db.execute("SELECT max(event_id) FROM excel_files").fetchone()[0]
        archived = prepare_archived(self.db, lot, eid, LUIS)
        self.assertEqual(archived.deliver(), payload)
        with patch("review_downloads.monotonic", return_value=archived.expires+1):
            with self.assertRaisesRegex(ValueError,"venció"):
                archived.deliver()
        self.assertEqual(len(workbook_rows(store.archived_excel(self.db,lot,eid))),2)
        rid, = [min(store.review_snapshot(self.db,lot)["entries"])]
        with self.db:
            self.db.execute("UPDATE records SET data=json_set(data,'$.signed',null) WHERE id=?", (rid,))
        workbook = prepare_review(self.db,lot,ANA)
        self.assertEqual((workbook.excluded,workbook.partial),(1,True))
        self.assertEqual(len(workbook_rows(workbook.payload)),1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM records WHERE status='Aprobado'").fetchone()[0],2)

    def test_bloqueo_sqlite_espera_y_se_recupera_sin_repetir(self):
        self.db.execute("BEGIN IMMEDIATE")
        started = Event()
        def pending_write():
            with closing(store.connect_existing(self.path)) as other:
                started.set()
                return store.new_lot(other, "Bloqueado", "digest-bloqueo", ANA)
        with ThreadPoolExecutor(max_workers=1) as pool:
            handle = pool.submit(pending_write)
            self.assertTrue(started.wait(10))
            self.assertFalse(handle.done())
            self.db.rollback()
            lot = handle.result(timeout=10)
        self.assertEqual(self.db.execute("SELECT count(*) FROM lots WHERE id=?", (lot,)).fetchone()[0], 1)
        with closing(store.connect_existing(self.path)) as other:
            self.db.execute("BEGIN IMMEDIATE")
            other.execute("PRAGMA busy_timeout=15")
            with self.assertRaises(sqlite3.OperationalError) as busy:
                store.new_lot(other, "Sin guardado", "digest-reintento", LUIS)
            self.assertEqual(busy.exception.sqlite_errorcode, sqlite3.SQLITE_BUSY)
            self.db.rollback()
            recovered = store.new_lot(other, "Reintento", "digest-reintento", LUIS)
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit WHERE lot=? AND action='carga'", (recovered,)).fetchone()[0], 1)

    def test_interrupcion_recuperacion_y_respaldo_sqlite(self):
        lot = self.load(970971)
        self.approve(lot)
        interrupted = store.new_lot(self.db,"Pendiente tras reinicio","interrumpida",ELENA)
        store.save_page(self.db,interrupted,"parcial.pdf",1,"sintetico",None,[],"Página sintética",ELENA)
        store.recover_interrupted(self.db)
        store.recover_interrupted(self.db)
        path = self.path.with_name("restaurada.sqlite3")
        with closing(sqlite3.connect(path)) as restored:
            self.db.backup(restored)
        with closing(store.connect_existing(path)) as restored:
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0],"ok")
            self.assertFalse(restored.execute("PRAGMA foreign_key_check").fetchall())
            self.assertEqual(restored.execute("SELECT count(*) FROM records WHERE status='Aprobado'").fetchone()[0],1)
            self.assertEqual(tuple(restored.execute("SELECT status,pages,errors FROM lots WHERE id=?", (interrupted,)).fetchone()),
                             ("Interrumpido",1,1))
            self.assertEqual(restored.execute("SELECT count(*) FROM audit WHERE lot=? AND action='procesamiento_interrumpido'",
                                              (interrupted,)).fetchone()[0],1)

    def test_un_error_ocr_deja_evidencia_y_no_inventa_movimientos(self):
        class MissingOCR:
            def read_page(self, png):
                raise RuntimeError("Lector de ensayo no disponible")
        lot = process(self.db, "lector-parcial.png", scanned(page(970980)), ELENA, ocr=MissingOCR())
        self.assertEqual(len(store.review_snapshot(self.db,lot)["entries"]),0)
        evidence = self.db.execute("SELECT after_json FROM audit WHERE lot=? AND action='error'", (lot,)).fetchone()[0]
        self.assertIn("Lector de ensayo no disponible",json.loads(evidence)["detalle"])
        self.assertEqual(json.loads(evidence)["contexto_operador"]["resultado"],"Error")
        self.assertEqual(self.db.execute("SELECT status FROM lots WHERE id=?", (lot,)).fetchone()[0],"Con errores")
