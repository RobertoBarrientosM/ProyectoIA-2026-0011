"""Acceptance tests against synthetic dispatch guides and independent SQLite."""
from contextlib import closing
from io import BytesIO
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
import json
import tempfile

import pymupdf
from openpyxl import load_workbook

import store
from center_catalog import Center, CenterCatalog, active_catalog
from engine import page_inputs
from extract import extract_page
from inventory_routes import DIRECT, OUTSIDE_INVENTORY, UNKNOWN, assess_movement
from review_downloads import partial_review
from rules import material_text
from service import process
from simple_review import material_row, requires_decision
from test_v07 import EXPECTED, EmptyOCR, synthetic_pdf

ROOT = Path(__file__).resolve().parents[1]
ACTOR = "Operador ficticio"
MAT = [("Contrapesos", 3, "UN")]


class MovementTests(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-v08-")
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name) / "guias.sqlite3"
        self.db = store.connect(self.db_path)
        self.addCleanup(lambda: self.db.close())

    def load(self, spec, observations=()):
        payload = synthetic_pdf(spec)
        if observations:
            with pymupdf.open(stream=payload, filetype="pdf") as book:
                for y, text in observations:
                    book[0].insert_text((25, y), text, fontsize=10)
                payload = book.tobytes()
        return process(self.db, "ensayo-v08.pdf", payload, ACTOR, ocr=EmptyOCR())

    def entries(self, lot):
        return list(store.review_snapshot(self.db, lot)["entries"].values())

    def approve(self, lot):
        ready = store.review_snapshot(self.db, lot)["ready"]
        self.assertTrue(ready)
        store.approve_batch(self.db, lot, ready, ACTOR, confirmed=True)

    def test_dos_materiales_realmente_normalizados_y_exportados(self):
        materials = [("Otros CONO DE MORTALIDAD", 4, "UN"), ("Otros RECEPTÁCULO DE MORTALIDAD", 7, "UN")]
        lot = self.load([("981001", "Centro Ensayo", "Patio Cardonal", materials)])
        expected = [("CONO DE MORTALIDAD", "Conos", "UN"), ("RECEPTÁCULO DE MORTALIDAD", "Conos", "UN")]
        entries = self.entries(lot)
        self.assertEqual([(e["data"]["desc"], e["data"]["category"], e["data"]["unit"]) for e in entries], expected)
        for entry, (raw, _, _) in zip(entries, materials, strict=True):
            self.assertEqual(entry["data"]["desc_raw"], raw)
            self.assertEqual(entry["data"]["desc_documental"], raw)
            self.assertEqual(material_row(entry, False)["Material"], material_text(raw))
        self.approve(lot)
        with closing(load_workbook(BytesIO(store.review_excel(self.entries(lot))))) as book:
            rows = list(book.active.values)
        self.assertEqual(rows[0], EXPECTED)
        self.assertEqual([(r[4], r[3], r[6]) for r in rows[1:]],
                         [("CONO DE MORTALIDAD", "Conos", 4), ("RECEPTÁCULO DE MORTALIDAD", "Conos", 7)])

    def test_otros_genuino_y_al_final_se_conservan(self):
        names = ["OTROS REPUESTOS", "Lote de otros insumos", "Otros CONO DE MORTALIDAD Y ACCESORIOS"]
        lot = self.load([("981002", "Centro Ensayo", "Patio Cardonal", [(n, 1, "UN") for n in names])])
        self.assertEqual([e["data"]["desc"] for e in self.entries(lot)], names)

    def test_ocr_de_windows_normaliza_materiales_y_lee_un_en_columnas_separadas(self):
        from engine import WindowsOCR
        payload = synthetic_pdf([("981099","Centro Ensayo","Patio Cardonal",
                                  [("Otros CONO DE MORTALIDAD",4,"UN"),
                                   ("Otros RECEPTÁCULO DE MORTALIDAD",7,"UN")])], unit_x=302)
        _, image, _ = next(page_inputs("ensayo.pdf",payload))
        ocr=WindowsOCR()
        lot=process(self.db,"guia-rasterizada.png",image,ACTOR,ocr=ocr)
        self.assertEqual([(e["data"]["desc"], e["data"]["unit"], e["data"]["signed"]) for e in self.entries(lot)],
                         [("CONO DE MORTALIDAD","UN",4),("RECEPTÁCULO DE MORTALIDAD","UN",7)])

    def test_corchete_aislado_solo_en_lectura_ocr_conocida(self):
        raw = "Otros RECEPTÁCULO DE MORTALIDAD]"
        self.assertEqual(material_text(raw, from_ocr=True), "RECEPTÁCULO DE MORTALIDAD")
        self.assertEqual(material_text(raw), raw)
        self.assertEqual(material_text("Otros REPUESTOS]", from_ocr=True), "Otros REPUESTOS]")

    def test_receptaculo_con_unidad_ausente_queda_pendiente(self):
        lot = self.load([("981003", "Centro Ensayo", "Patio Cardonal",
                          [("Otros RECEPTÁCULO DE MORTALIDAD", 8, "")])])
        row, = self.entries(lot)
        self.assertIn("unidad", row["alerts"])
        self.assertIsNone(row["data"]["unit"])

    def test_descripcion_en_dos_lineas_y_encabezado_repetido(self):
        payload = synthetic_pdf([("981004", "Centro Ensayo", "Patio Cardonal",
                                  [("Otros\nCONO DE MORTALIDAD", 4, "UN"),
                                   ("Otros RECEPTÁCULO DE MORTALIDAD", 7, "UN")])])
        _, _, lines = next(page_inputs("guia.pdf", payload))
        heading = next(line for line in lines if any(w[0] == "CANTIDAD" for w in line))
        duplicate_ocr_heading = [[(text, x, y + 2, width, height) for text, x, y, width, height in heading]]
        rows, _ = extract_page(lines + duplicate_ocr_heading, "guia.pdf", 1, digital=True)
        self.assertEqual([(r["desc"], r["signed"]) for r in rows],
                         [("CONO DE MORTALIDAD",4),("RECEPTÁCULO DE MORTALIDAD",7)])
        self.assertEqual(rows[0]["desc_documental"], "Otros CONO DE MORTALIDAD")

    def test_el_mismo_codigo_en_dos_filas_fisicas_se_conserva(self):
        payload = synthetic_pdf([("981005", "Centro Ensayo", "Patio Cardonal",
                                  [("Otros CONO DE MORTALIDAD", 4, "UN"), ("Otros CONO DE MORTALIDAD", 4, "UN")])])
        _, _, lines = next(page_inputs("guia.pdf", payload))
        lines = [[("7100", *w[1:]) if w[0] == "7101" else w for w in line] for line in lines]
        rows, _ = extract_page(lines, "guia.pdf", 1, digital=True)
        self.assertEqual([(r["i"], r["code"], r["desc"]) for r in rows],
                         [(1,"7100","CONO DE MORTALIDAD"),(2,"7100","CONO DE MORTALIDAD")])

    def test_pdf_mixto_y_efectos_sin_cambiar_excel(self):
        routes = [
            ("Centro Ensayo", "Patio Cardonal", "Entrada", [("Patio Cardonal",3)]),
            ("Patio Lavoz", "Centro Ensayo", "Salida", [("Patio Lavoz",-3)]),
            ("Patio Álvarez", "Proveedor Ensayo", "Salida", [("Patio Álvarez",-3)]),
            ("Centro Ensayo", "Proveedor Ensayo", DIRECT, []),
            ("Centro Ensayo", "Vertedero Ensayo", DIRECT, []),
            ("Patio Cardonal", "Patio Lavoz", "Traslado", [("Patio Cardonal",-3),("Patio Lavoz",3)]),
            ("Centro Ensayo", "Patio sin lectura", UNKNOWN, []),
        ]
        lot = self.load([(str(981020+i), origin, dest, MAT) for i,(origin,dest,_,_) in enumerate(routes)])
        self.assertEqual([e["movement"]["clase"] for e in self.entries(lot)], [r[2] for r in routes])
        self.assertTrue(all(not e["inventory_effects"] for e in self.entries(lot)))
        self.approve(lot)
        entries = self.entries(lot)
        self.assertEqual(len(entries), len(routes))
        for entry, (_, _, classification, effects) in zip(entries, routes, strict=True):
            self.assertEqual(entry["movement"]["clase"], classification)
            self.assertEqual([(v["patio"],v["cantidad"]) for v in entry["inventory_effects"]], effects)
            if classification == DIRECT:
                self.assertEqual(entry["state"], OUTSIDE_INVENTORY)
            if classification == UNKNOWN:
                self.assertIn("patio", entry["alerts"])
        with closing(load_workbook(BytesIO(store.review_excel(entries)))) as book:
            rows = list(book.active.values)
        self.assertEqual(rows[0], EXPECTED)
        self.assertEqual([r[5] for r in rows[1:]], ["981020","981021","981022","981025"])
        self.assertEqual([r[6] for r in rows[1:]], [3,3,3,3])

    def test_directo_completo_fuera_de_cola_y_sin_parcialidad(self):
        lot = self.load([("981030", "Centro Ensayo", "Proveedor Ensayo", MAT),
                         ("981031", "Centro Ensayo", "Patio Cardonal", MAT)])
        self.approve(lot)
        view = store.review_snapshot(self.db,lot)
        self.assertFalse(any(requires_decision(group) for group in view["groups"].values()))
        self.assertFalse(partial_review(self.db,lot,view))
        self.assertEqual([p["Directos externos"] for p in store.page_coverage(self.db,lot,view)], [1,0])

    def test_referencia_confirmada_y_destino_documental_distinto(self):
        center = Center("ficticio-1", "Ensayo Norte", 1)
        catalog = CenterCatalog([center],[{"alias":"Centro Prueba Norte","center_id":center.id,"evidence":"Guía sintética"}],
                                "ensayo", [{"centro_id":center.id,"estado":"confirmada",
                                            "patio":"Patio Álvarez","fuente":"Acta ficticia 1"}])
        with patch("inventory_routes.active_catalog",return_value=catalog):
            lot = self.load([("981040", "Centro Prueba Norte", "Patio Lavoz", MAT)])
            row, = self.entries(lot)
            source, = row["movement"]["referencias_centros"]
            self.assertEqual((source["centro_id"],source["patio"],source["difiere"]),
                             ("ficticio-1","Patio Álvarez",True))
            self.assertEqual((row["data"]["dest"],row["data"]["dest_raw"]),("Patio Lavoz","Patio Lavoz"))
            self.assertNotIn("patio",row["alerts"])
            self.approve(lot)
            self.assertEqual(self.entries(lot)[0]["inventory_effects"],
                             [{"patio":"Patio Lavoz","cantidad":3,"unidad":"UN"}])
            unknown = assess_movement({"origin":"Centro Prueba Norte","dest":None},catalog)
            self.assertEqual(unknown["clase"],UNKNOWN)
            self.assertEqual(unknown["referencias_centros"][0]["patio"],"Patio Álvarez")

    def test_interfaz_muestra_clase_y_normalizacion_con_editor_precargado(self):
        import os
        from streamlit.testing.v1 import AppTest
        lot = self.load([("981041","Centro Ensayo","Patio Cardonal",
                          [("Otros RECEPTÁCULO DE MORTALIDAD", 7, "UN")])])
        app = AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=30)
        app.session_state["active-lot"] = lot
        with patch.dict(os.environ, {"GUIAS_DATA_DIR": str(self.db_path.parent)}):
            app.run()
            next(item for item in app.selectbox if item.label == "Patio").set_value("Cardonal")
            next(t for t in app.text_input if t.label=="Nombre").set_value(ACTOR).run()
            next(b for b in app.button if b.label=="No").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(next(t for t in app.text_input if t.label=="Origen").value,"Centro Ensayo")
            self.assertEqual(next(t for t in app.text_input if t.label=="Destino").value,"Patio Cardonal")
            frames = [d.value for d in app.dataframe if "Movimiento" in d.value.columns]
            self.assertTrue(any("Entrada al patio" in set(frame["Movimiento"]) and
                                "RECEPTÁCULO DE MORTALIDAD" in set(frame["Material"]) for frame in frames))

    def test_diccionario_exige_id_y_evidencia_y_distingue_no_confirmados(self):
        catalog = active_catalog()
        self.assertIn(len(catalog.centers), (6,325))
        self.assertTrue(all(catalog.habitual(center.id)["estado"]=="no confirmada" for center in catalog.centers))
        center = Center("ficticio", "Ensayo Norte", 1)
        item = {"centro_id":center.id,"estado":"confirmada","patio":"Patio Cardonal"}
        with self.assertRaises(ValueError):
            CenterCatalog([center], [], "ensayo", [item])
        with self.assertRaises(ValueError):
            CenterCatalog([center], [], "ensayo", [item | {"estado":"no confirmada"}])
        with self.assertRaises(ValueError):
            CenterCatalog([center], [], "ensayo", [item | {"centro_id":"ajeno","fuente":"Acta ficticia"}])

    def test_observacion_directa_corroborada_se_conserva(self):
        catalog = CenterCatalog([Center("ficticio", "Ensayo Norte", 1)], [], "ensayo")
        with patch("observation_routes.active_catalog", return_value=catalog):
            lot = self.load([("981050", "Centro Ensayo Norte", "Proveedor Ensayo", MAT)],
                            [(474,"Observaciones: Traslado desde Centro Ensayo Norte hacia Proveedor Ensayo")])
        row, = self.entries(lot)
        self.assertEqual(row["movement"]["clase"], DIRECT)
        self.assertEqual(row["movement"]["fuente"], "observación verificada")
        self.assertEqual(row["state"],OUTSIDE_INVENTORY)

    def test_centro_parcial_en_observacion_no_resuelve_familia_ambigua(self):
        catalog = CenterCatalog([Center("n", "Ensayo Norte", 1), Center("s", "Ensayo Sur", 2)], [], "ensayo")
        with patch("observation_routes.active_catalog", return_value=catalog):
            lot = self.load([("981051", "Centro Ensayo", "Proveedor Ensayo", MAT)],
                            [(474,"Observaciones: Traslado desde Centro Ensayo hacia Proveedor Ensayo")])
        row, = self.entries(lot)
        self.assertEqual(row["movement"]["clase"], UNKNOWN)
        self.assertIn("patio", row["alerts"])

    def test_observaciones_contradictorias_bloquean_sin_efectos(self):
        lot = self.load([("981060", "Centro Ensayo", "Patio Cardonal", MAT)],
                        [(473,"Observaciones: Traslado desde Patio Cardonal hacia Patio Lavoz"),
                         (490,"Traslado desde Patio Cardonal hacia Patio Alvarez")])
        row, = self.entries(lot)
        self.assertEqual(row["movement"]["clase"], UNKNOWN)
        self.assertIn("patio",row["alerts"])
        self.assertFalse(store.review_snapshot(self.db,lot)["ready"])
        self.assertEqual((row["data"]["origin_raw"],row["data"]["dest_raw"]),("Centro Ensayo","Patio Cardonal"))

    def test_salida_con_destino_fisico_y_destinatario_distintos(self):
        lot=self.load([("981061","Patio Cardonal","Centro Ensayo",MAT)])
        entry,=self.entries(lot)
        self.assertEqual(entry["movement"]["clase"],"Salida")
        self.assertEqual(entry["data"]["dest_raw"],"Centro Ensayo")
        from rules import document_locations
        _, dest, _, _ = document_locations("Patio Cardonal","Centro Ensayo",None,"",
                                           recipient="Operador Logístico Spa")
        self.assertEqual(dest,"Centro Ensayo")
        _, dest, _, _ = document_locations("Patio Cardonal","Proveedor Ensayo",None,"",
                                           recipient="Proveedor Distinto")
        self.assertIsNone(dest)

    def test_reinicio_y_proteccion_de_un_traslado_aprobado(self):
        lot = self.load([("981070","Patio Cardonal","Patio Lavoz",MAT)])
        self.approve(lot)
        rid = self.entries(lot)[0]["row"]["id"]
        self.db.close()
        self.db = store.connect_existing(self.db_path)
        persisted = self.db.execute("SELECT data,version FROM records WHERE id=?",(rid,)).fetchone()
        data = json.loads(persisted["data"])
        self.assertEqual(data["movimiento"]["clase"], "Traslado")
        self.assertEqual([v["cantidad"] for v in data["efectos_inventario"]], [-3,3])
        with self.assertRaises(ValueError):
            store.change(self.db,rid,persisted["version"],ACTOR,{"dest":"Patio Álvarez"})
        self.assertEqual(tuple(self.db.execute("SELECT data,version FROM records WHERE id=?",(rid,)).fetchone()),
                         tuple(persisted))
        store.change(self.db,rid,persisted["version"],ACTOR,action="reabrir",reopen_reason="Ensayo de recotejo")
        self.assertEqual(self.entries(lot)[0]["inventory_effects"],[])
