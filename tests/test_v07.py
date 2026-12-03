"""Fixtures generated here are wholly fictitious; PDFs and SQLite live only for each test."""
import hashlib
import json
import os
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

import store
from engine import page_inputs, WindowsOCR
from inicializar import initialize
from service import process, process_uploads
from review_downloads import prepare_review
from rules import location, movement_type
from operator_actions import checked_resolve_document
from verificar_ocr import check as check_ocr

from io import BytesIO
import pymupdf

def synthetic_pdf(spec, *, unit_x=267):
    """Generate fresh PDF bytes. Each page has a fictitious header and a table."""
    with pymupdf.open() as doc:
        for folio, origin, dest, materials in spec:
            page = doc.new_page(width=595, height=720)
            def line(x, y, value):
                page.insert_text((x, y), value, fontsize=10)
            if folio is None:
                line(30, 55, "Hoja de ensayo sin tabla")
                continue
            line(340, 26, "R.U.T.: 00.000.003-5")
            line(340, 46, f"N {folio}")
            line(340, 72, "Fecha: 24/11/2026")
            line(25, 100, "Origen: "+origin)
            line(25, 125, "Destino: "+dest)
            if origin.startswith("Patio"):
                line(25, 149, "Señor(es): "+dest)
            for x, name in [(25,"CODIGO"),(90,"PRODUCTO"),(unit_x,"UNIDAD"),(345,"CANTIDAD"),(490,"PRECIO")]:
                line(x, 198, name)
            for index,(material,qty,unit) in enumerate(materials):
                for x,value in [(25,str(7100+index)),(90,material),(unit_x,unit),(365,str(qty)),(500,"0")]:
                    line(x,230+32*index,value)
            line(25, 260+32*len(materials), "TOTAL")
        return doc.tobytes()

ROOT = Path(__file__).resolve().parents[1]
MAT = [("Contrapesos", 3, "UN"), ("Boyas", 2, "UN")]
GOOD = ("970101", "Centro Ensayo", "Patio Cardonal", MAT)
BLANK = (None, None, None, [])
EXPECTED = ("Fecha", "Origen", "Destino", "Categoría", "Material", "GD", "Cantidad",
            "Transportista", "Solicita", "Obs", "Precio lista", "Ahorro")

class EmptyOCR:
    def read_page(self, png):
        return [], png

class CandidateTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-")
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        env = patch.dict(os.environ, {"GUIAS_DATA_DIR": str(self.folder)})
        env.start()
        self.addCleanup(env.stop)
        self.path = initialize()
        self.db = store.connect_existing(self.path)
        self.addCleanup(lambda: self.db.close())

    def run_pages(self, *pages):
        return process(self.db, "ensayo.pdf", synthetic_pdf(pages), "Operador ensayo", ocr=EmptyOCR())

    def snapshot(self, lot):
        return store.review_snapshot(self.db, lot)

    def coverage(self, lot):
        return store.page_coverage(self.db, lot, self.snapshot(lot))

    def approve_ready(self, lot):
        ready = self.snapshot(lot)["ready"]
        self.assertTrue(ready)
        return store.approve_batch(self.db, lot, ready, "Operador ensayo", confirmed=True)

    def test_pdf_un_movimiento(self):
        lot = self.run_pages((*GOOD[:3], MAT[:1]))
        row, = self.snapshot(lot)["entries"].values()
        self.assertEqual((row["data"]["desc"], row["data"]["signed"], row["data"]["unit"]),
                         ("Contrapeso", 3, "UN"))
        self.assertEqual(row["data"]["ocr_source"], "PDF digital")
        self.assertEqual(row["data"]["category"], "Contrapeso")
        self.assertEqual(row["data"]["desc_raw"], "Contrapesos")

    def test_pdf_multipagina_multimaterial(self):
        lot = self.run_pages(GOOD, ("970102", "Patio Cardonal", "Centro Sur", MAT[:1]))
        self.assertEqual([p["Movimientos"] for p in self.coverage(lot)], [2, 1])
        self.assertEqual(len(self.approve_ready(lot)), 3)
        self.assertEqual({p["Estado"] for p in self.coverage(lot)}, {"Movimientos verificados"})

    def test_sin_filas_reinicio_y_descarte_explicito(self):
        lot = self.run_pages(GOOD, BLANK)
        self.approve_ready(lot)
        self.db.close()
        self.db = store.connect_existing(self.path)
        pages = self.coverage(lot)
        self.assertEqual([p["Estado"] for p in pages], ["Movimientos verificados", "Sin movimientos · revisar página"])
        issue, = self.snapshot(lot)["open_documents"]
        self.assertEqual((issue["source"], issue["number"], issue["page_id"]), ("ensayo.pdf", 2, pages[1]["id"]))
        with self.assertRaises(ValueError):
            checked_resolve_document(self.db, lot, issue["id"], "Ensayo", "Ok", disposition="Excluida con motivo")
        store.resolve_document(self.db, lot, issue["id"], "Ensayo", "Se solicitó una copia legible.")
        self.assertEqual(self.coverage(lot)[1]["Estado"], "Sin movimientos · revisar página")
        checked_resolve_document(self.db, lot, issue["id"], "Ensayo",
                                 "La página dos del documento de ensayo corresponde a una carátula en blanco.",
                                 disposition="Excluida con motivo")
        self.assertEqual(self.coverage(lot)[1]["Estado"], "Descartada con motivo")
        self.assertEqual(self.coverage(lot)[1]["Movimientos"], 0)

    def test_entrada_salida_y_traslado_directo(self):
        lot = self.run_pages(GOOD, ("970102","Patio Lavoz","Centro Ensayo",MAT[:1]),
                             ("970103","Centro Ensayo","Proveedor Ensayo",MAT[:1]))
        rows = list(self.snapshot(lot)["entries"].values())
        self.assertEqual([r["data"]["direction"] for r in rows], ["Entrada","Entrada","Salida",None])
        self.assertEqual(rows[2]["data"]["signed"], 3)
        self.assertEqual(rows[3]["state"], "Sin efecto de inventario")
        self.assertEqual(rows[3]["movement"]["clase"], "Directo externo")
        self.assertEqual(rows[3]["inventory_effects"], [])
        self.assertEqual(len(self.approve_ready(lot)), 3)
        self.assertEqual(location("Bodega Aysén"), "Patio Álvarez")
        self.assertIsNone(movement_type("Base Melinka","Patio Álvarez"))

    def test_despacho_directo_regional_sin_patio_inferido(self):
        from rules import document_locations
        origin, dest, provider, excluded = document_locations("Centro Ensayo","Reciclajes Ensayo",None,"Puerto Aysén")
        self.assertEqual((origin,dest,provider,excluded), ("Centro Ensayo","Reciclajes Ensayo","Reciclajes Ensayo",False))
        self.assertIsNone(movement_type(origin,dest,provider))

    def test_unidad_documental_sin_conversion(self):
        lot = self.run_pages((*GOOD[:3], [("Cabos",7,"M"),("Planzas",4,"KG"),("Residuos",2,"M3")]))
        rows = [e["data"] for e in self.snapshot(lot)["entries"].values()]
        self.assertEqual([(r["signed"],r["unit"]) for r in rows], [(7,"M"),(4,"KG"),(2,"M³")])

    def test_fallo_render_en_pagina_intermedia_conserva_la_siguiente(self):
        original = pymupdf.Page.get_pixmap
        def render(page, *args, **kwargs):
            if page.number == 1:
                raise ValueError("Página de ensayo ilegible")
            return original(page, *args, **kwargs)
        with patch.object(pymupdf.Page, "get_pixmap", render):
            lot = self.run_pages(GOOD,GOOD,("970103", "Centro Ensayo","Patio Lavoz",MAT[:1]))
        pages = self.coverage(lot)
        self.assertEqual([(p["Página"],p["Movimientos"]) for p in pages], [(1,2),(2,0),(3,1)])
        self.assertIn("ilegible",pages[1]["Motivo"])
        self.assertEqual(len(self.snapshot(lot)["open_documents"]),1)

    def test_segunda_tabla_en_la_misma_pagina(self):
        pdf=synthetic_pdf([(*GOOD[:3], MAT[:1])])
        with pymupdf.open(stream=pdf,filetype="pdf") as doc:
            page=doc[0]
            for x,name,value in [(25,"CODIGO","8101"),(90,"PRODUCTO","Boyas"),(267,"UNIDAD","UN"),
                                 (345,"CANTIDAD","2"),(490,"PRECIO","0")]:
                page.insert_text((x,460),name,fontsize=10)
                page.insert_text((x+15 if name=="CANTIDAD" else x,496),value,fontsize=10)
            payload=doc.tobytes()
        lot=process(self.db,"dos_tablas.pdf",payload,"Ensayo",ocr=EmptyOCR())
        self.assertEqual([e["data"]["desc"] for e in self.snapshot(lot)["entries"].values()],["Contrapeso","Boyas"])

    def test_texto_parcial_y_ocr_sin_lectura_conservan_filas(self):
        with patch("service.reliable_digital_page",return_value=False):
            lot=self.run_pages(GOOD)
        page,=self.coverage(lot)
        self.assertEqual((page["Movimientos"],page["Estado"]),(2,"Movimientos pendientes de revisión"))
        self.assertFalse(self.snapshot(lot)["ready"])
        self.assertEqual(len(self.snapshot(lot)["open_documents"]),1)

    def test_observacion_explicita_prioriza_tramo_y_conserva_encabezado(self):
        guide = (GOOD[0], "Centro Estrella Ficticia", GOOD[2], GOOD[3])
        with pymupdf.open(stream=synthetic_pdf([guide]), filetype="pdf") as doc:
            doc[0].insert_text((25,475),"Observaciones: Traslado desde Patio Cardonal hacia Patio Lavoz",fontsize=10)
            payload=doc.tobytes()
        lot=process(self.db,"observacion.pdf",payload,"Ensayo",ocr=EmptyOCR())
        row=next(iter(self.snapshot(lot)["entries"].values()))["data"]
        self.assertEqual((row["origin"],row["dest"],row["direction"]),("Patio Cardonal","Patio Lavoz","Traslado"))
        self.assertEqual((row["origin_raw"],row["dest_raw"]),(guide[1],guide[2]))
        self.assertEqual(row["route_observation"]["state"],"propuesta")

    def test_filas_digitales_identificadas_ausentes_en_ocr(self):
        from extract import extract_page
        payload=synthetic_pdf([GOOD])
        _,_,lines=next(page_inputs("ensayo.pdf",payload))
        rows,note=extract_page(lines,"ensayo.pdf",1,digital=True)
        with patch("service.reliable_digital_page",return_value=False), patch("service.interpret",return_value=(rows[1:],note)):
            lot=process(self.db,"ensayo.pdf",payload,"Ensayo",ocr=EmptyOCR())
        entries=list(self.snapshot(lot)["entries"].values())
        self.assertEqual([r["data"]["desc"] for r in entries],["Contrapeso","Boyas"])
        self.assertEqual([r["data"]["i"] for r in entries],[1,2])
        self.assertFalse(self.snapshot(lot)["ready"])

    def test_familias_con_unidad_impresa(self):
        names=["Contrapesos","Boyas","Flotadores","Postes","Calzos","Barandas","Bases","Pasillos","Bins","Equipos operativos"]
        lot=self.run_pages((*GOOD[:3],[(name,i+1,"UN") for i,name in enumerate(names)]))
        rows=list(self.snapshot(lot)["entries"].values())
        self.assertEqual([(e["data"]["signed"],e["data"]["unit"]) for e in rows],[(i+1,"UN") for i in range(len(names))])

    def test_ocr_ilegible_e_incidencia(self):
        lot = self.run_pages(BLANK)
        self.assertFalse(self.snapshot(lot)["ready"])
        self.assertEqual(self.coverage(lot)[0]["Movimientos"], 0)
        self.assertEqual(len(self.snapshot(lot)["open_documents"]), 1)

    def test_ocr_espanol_real(self):
        langs, reading = check_ocr()
        self.assertIn("es-ES", langs)
        self.assertEqual(reading.casefold(), "prueba de patio 27")
        _, png, _ = next(page_inputs("ensayo.pdf", synthetic_pdf([GOOD])))
        lot = process(self.db, "escaneo.png", png, "Ensayo", ocr=WindowsOCR())
        rows = [e["data"] for e in self.snapshot(lot)["entries"].values()]
        self.assertEqual([(r["desc"],r["signed"]) for r in rows], [("Contrapeso",3),("Boyas",2)])

    def test_duplicado_y_aprobacion_repetida(self):
        pdf = synthetic_pdf([GOOD])
        lot = process_uploads(self.db,[("uno.pdf",pdf),("copia.pdf",pdf)],"Ensayo",ocr=EmptyOCR())
        expected = self.snapshot(lot)["ready"]
        self.assertEqual(len(self.approve_ready(lot)),2)
        with self.assertRaises(ValueError):
            store.approve_batch(self.db,lot,expected,"Ensayo",confirmed=True)
        self.assertEqual(len(self.snapshot(lot)["entries"]),2)
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit WHERE lot=? AND action='archivo_repetido_omitido'",(lot,)).fetchone()[0],1)

    def test_corregir_pendiente_y_proteger_aprobado(self):
        lot = self.run_pages(GOOD)
        first, second = self.snapshot(lot)["entries"].values()
        rid = first["row"]["id"]
        store.change(self.db, rid, first["row"]["version"], "Ensayo", action="aprobar")
        baseline = tuple(self.db.execute("SELECT * FROM records WHERE id=?",(rid,)).fetchone())
        store.change(self.db, second["row"]["id"], second["row"]["version"], "Ensayo", {"desc":"Boyas de ensayo"})
        with self.assertRaises(ValueError):
            store.change(self.db,rid,self.snapshot(lot)["entries"][rid]["row"]["version"],"Ensayo",{"desc":"Cambio"})
        self.assertEqual(tuple(self.db.execute("SELECT * FROM records WHERE id=?",(rid,)).fetchone()), baseline)

    def test_entrega_excel_parcial_12_columnas(self):
        lot = self.run_pages(GOOD,BLANK)
        self.approve_ready(lot)
        result = prepare_review(self.db, lot, "Ensayo")
        self.assertIn("Revision_parcial_", result.filename)
        data = result.deliver()
        self.assertEqual(hashlib.sha256(data).hexdigest(), result.sha256)
        book = load_workbook(BytesIO(data))
        rows = list(book.active.values)
        self.assertEqual(rows[0],EXPECTED)
        self.assertEqual([(r[4],r[6]) for r in rows[1:]],[("Contrapeso",3),("Boyas",2)])
        self.assertEqual(rows[1][0].date().isoformat(),"2026-11-24")
        self.assertEqual(self.coverage(lot)[1]["Estado"],"Sin movimientos · revisar página")

    def test_interfaz_correccion_precargada_y_aviso_parcial(self):
        lot = self.run_pages(GOOD,BLANK)
        app = AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=30)
        app.session_state["active-lot"]=lot
        app.run()
        self.assertFalse(app.exception)
        next(item for item in app.selectbox if item.label == "Patio").set_value("Cardonal")
        next(t for t in app.text_input if t.label=="Nombre").set_value("Operador ensayo").run()
        next(b for b in app.button if b.label=="No").click().run()
        self.assertFalse(app.exception)
        editors = [frame.value for frame in app.dataframe if hasattr(frame.value,"columns") and "Material" in frame.value.columns]
        self.assertTrue(any(set(df["Material"])=={"Contrapeso","Boyas"} for df in editors))
        self.assertTrue(any("Exportación parcial" in x.value for x in app.warning))
        self.assertTrue(any(x.label=="Página que requiere revisión" for x in app.selectbox))

    def test_veto_a_almacenamiento_externo_y_enlaces(self):
        from local_data import local_database
        with tempfile.TemporaryDirectory() as outside:
            foreign=Path(outside)/"ajena.sqlite3"
            for fn in (store.connect,store.connect_existing):
                with self.assertRaises(ValueError):
                    fn(foreign)
            self.assertFalse(foreign.exists())
        link=self.folder/"enlace.sqlite3"
        os.link(self.path,link)
        with self.assertRaises(ValueError):
            local_database(link)

    def test_flujo_desde_carga_por_interfaz_hasta_excel(self):
        app=AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=45).run()
        next(item for item in app.selectbox if item.label == "Patio").set_value("Cardonal")
        next(t for t in app.text_input if t.label=="Nombre").set_value("Operador ensayo").run()
        app.file_uploader[0].upload("lote.pdf",synthetic_pdf([GOOD]),"application/pdf").run()
        next(b for b in app.button if b.label=="Procesar").click().run()
        self.assertFalse(app.exception)
        next(b for b in app.button if b.label=="Sí").click().run()
        self.assertFalse(app.exception)
        app.session_state["work-tab"]="Descargar Excel"
        app.run()
        artifact = app.session_state["descarga-revision"]
        next(b for b in app.button if b.label.startswith("Descargar Excel")).click().run()
        self.assertFalse(app.exception)
        rows = list(load_workbook(BytesIO(artifact.payload)).active.values)
        self.assertEqual(self.db.execute("SELECT count(*) FROM audit WHERE action='descarga_excel_revision'").fetchone()[0], 1)
        self.assertEqual(rows[0], EXPECTED)
        self.assertEqual([r[4] for r in rows[1:]],["Contrapeso","Boyas"])

    def test_reinicio_app_en_otro_proceso(self):
        import subprocess
        import sys
        lot=self.run_pages(GOOD,BLANK)
        self.approve_ready(lot)
        self.db.close()
        run = """import sys
from streamlit.testing.v1 import AppTest
app=AppTest.from_file('app/app.py',default_timeout=30)
app.session_state['active-lot']=sys.argv[1]
app.run()
next(item for item in app.selectbox if item.label=="Patio").set_value("Cardonal")
next(item for item in app.text_input if item.label=="Nombre").set_value("Ensayo reinicio").run()
assert not app.error and not app.exception
assert any('incidencias documentales' in w.value for w in app.warning)
assert any('Exportación parcial' in w.value for w in app.warning)
assert next(s for s in app.selectbox if s.label=='Página que requiere revisión').value['Página']==2
"""
        subprocess.run([sys.executable,"-B","-c",run,lot],cwd=ROOT,check=True,timeout=60)
        self.db=store.connect_existing(self.path)
        self.assertEqual([p["Aprobados"] for p in self.coverage(lot)],[2,0])

    def test_inicializacion_exclusiva(self):
        with self.assertRaises(FileExistsError):
            initialize()
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
        self.assertFalse(self.db.execute("PRAGMA foreign_key_check").fetchall())
