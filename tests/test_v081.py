"""Regressions for documentary labels in synthetic PDF, OCR, review and Excel."""
from contextlib import closing
from io import BytesIO
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import pymupdf
from openpyxl import load_workbook
from streamlit.testing.v1 import AppTest

from engine import WindowsOCR, page_inputs
from extract import extract_page
from rules import documentary_material
from service import process
import store
from test_v07 import EXPECTED, EmptyOCR

ROOT = Path(__file__).resolve().parents[1]
ACTOR = "Operador de ensayo"
EXAMPLES = [
    ("19999", "Otros\nCONO DE MORTALIDAD", 3, "UN"),
    ("19999", "otros : RECEPTÁCULO DE MORTALIDAD", 4, "UN"),
    ("19999", "OTROS\nCUERPO LOBERO CENTRAL 32x143", 5, "UN"),
    ("19999", "Otros FRONTAL LOBERO CODIGO(2406)", 1, "UN"),
    ("19999", "Otros    Maxi con basura industrial.", 4, "M3"),
    ("7104", "Otros\nrepuestos de taller", 6, "UN"),
    ("7105", "Lote de otros insumos", 2, "UN"),
]
EXPECTED_NAMES = ["CONO DE MORTALIDAD", "RECEPTÁCULO DE MORTALIDAD", "CUERPO LOBERO CENTRAL 32x143",
                  "FRONTAL LOBERO CODIGO(2406)", "Maxi con basura industrial.",
                  "Otros repuestos de taller", "Lote de otros insumos"]


def synthetic_dispatch(rows, *, step=38):
    with pymupdf.open() as doc:
        page = doc.new_page(width=595, height=672)
        def text(x, y, value):
            page.insert_text((x,y),value,fontsize=10)
        for x, y, label in [(340,26,"R.U.T.: 00.000.003-5"),(340,46,"N 990381"),(340,72,"Fecha: 24/11/2026"),
                            (25,100,"Origen: Centro Ensayo"),(25,125,"Destino: Patio Cardonal")]:
            text(x,y,label)
        for x, title in [(25,"CODIGO"),(90,"PRODUCTO"),(317,"UNIDAD"),(385,"CANTIDAD"),(492,"PRECIO")]:
            text(x,198,title)
        for i, (code, desc, qty, unit) in enumerate(rows):
            y = 230+step*i
            if code:
                text(25,y,code)
            for offset, part in enumerate(desc.splitlines()):
                text(90,y+11*offset,part)
            text(317,y,unit)
            text(417,y,str(qty))
            text(505,y,"0")
        text(25,230+step*len(rows),"TOTAL")
        return doc.tobytes()


class OtherLabelTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-v081-")
        self.addCleanup(folder.cleanup)
        self.db_path = Path(folder.name)/"guias.sqlite3"
        self.db = store.connect(self.db_path)
        self.addCleanup(lambda: self.db.close())

    def load(self, rows, *, ocr=None):
        return process(self.db, "ensayo.pdf", synthetic_dispatch(rows), ACTOR, ocr=ocr or EmptyOCR())

    def view(self, lot):
        return store.review_snapshot(self.db, lot)

    def test_pdf_con_varias_filas_genericas_y_datos_operacionales_iguales(self):
        data = synthetic_dispatch(EXAMPLES)
        _,_,lines = next(page_inputs("ensayo.pdf",data))
        with patch("extract.documentary_material",side_effect=lambda text,**kw:(text,None)):
            before,_ = extract_page(lines,"ensayo.pdf",1,digital=True)
        after,_ = extract_page(lines,"ensayo.pdf",1,digital=True)
        self.assertEqual([r["desc"] for r in after],EXPECTED_NAMES)
        for a,b in zip(before,after,strict=True):
            stable={"signed","qty","unit","unit_raw","category","category_status","origin","dest","gd","date","direction","code","i","desc_documental"}
            self.assertEqual({k:a[k] for k in stable},{k:b[k] for k in stable})
        self.assertEqual([r["code"] for r in after[:5]], ["19999"]*5)
        self.assertEqual([r["i"] for r in after], list(range(1,8)))
        self.assertEqual(after[2]["desc_documental"], "OTROS CUERPO LOBERO CENTRAL 32x143")
        self.assertTrue(after[2]["desc_normalizacion"]["etiqueta_en_linea_propia"])
        self.assertNotIn("desc_normalizacion",after[5])

    def test_ocr_de_imagen_extrae_prefijo_fusionado_y_etiqueta_aislada(self):
        data = synthetic_dispatch(EXAMPLES[2:5])
        _,preview,_ = next(page_inputs("ensayo.pdf",data))
        from service import interpret
        ocr=WindowsOCR()
        lines, image=ocr.read_page(preview)
        with patch("extract.documentary_material",side_effect=lambda text,**kw:(text,None)):
            prior,_=interpret(ocr,lines,image,"ensayo.png",1)
        lot=process(self.db,"ensayo.png",preview,ACTOR,ocr=ocr)
        rows=[e["data"] for e in self.view(lot)["entries"].values()]
        self.assertEqual([r["desc"].casefold() for r in rows],
                         [name.casefold() for name in EXPECTED_NAMES[2:5]])
        operational=("signed","qty","unit","unit_raw","category","origin","dest","direction")
        self.assertEqual([[r[k] for k in operational] for r in rows],
                         [[r[k] for k in operational] for r in prior])
        self.assertEqual((rows[0]["signed"], rows[0]["unit"]),(5,"UN"))
        self.assertTrue(rows[0]["desc_normalizacion"]["etiqueta_en_linea_propia"])
        self.assertFalse(rows[-1]["desc_normalizacion"]["etiqueta_en_linea_propia"])

    def test_sin_codigo_una_linea_aislada_proporciona_evidencia(self):
        rows=[("7102","Boyas",3,"UN"),(None,"Otros\nCUERPO LOBERO CENTRAL",2,"UN")]
        data=synthetic_dispatch(rows,step=20)
        _,_,lines=next(page_inputs("ensayo.pdf",data))
        products,_=extract_page(lines,"ensayo.pdf",1,digital=True)
        first,second=products
        self.assertEqual(first["desc"],"Boyas")
        self.assertEqual((second["desc"],second["code"]),("CUERPO LOBERO CENTRAL",None))
        self.assertTrue(second["desc_normalizacion"]["etiqueta_en_linea_propia"])
        self.assertIn("Código no confirmado", " ".join(second["issues"]))

    def test_regla_exige_evidencia_y_conserva_otros_legitimo(self):
        self.assertEqual(documentary_material(" OtRos  : \n maxi con basura industrial. ",code="19999")[0],
                         "maxi con basura industrial.")
        for raw,code,line in [("Otros repuestos",None,False),("Otros repuestos", "7100",True),
                              ("Otros", "19999",False),("Otros 123", "19999",False),
                              ("Cajas y otros insumos","19999",False)]:
            self.assertEqual(documentary_material(raw,code=code,isolated_label=line),(raw,None))
        self.assertEqual(documentary_material("Otros Otros repuestos",code="19999")[0],"Otros repuestos")

    def old_pending(self):
        lot=self.load([("19999","Otros Boyas",4,"UN")])
        rid,=self.view(lot)["entries"]
        with self.db:
            stored=json.loads(self.db.execute("SELECT data FROM records WHERE id=?",(rid,)).fetchone()[0])
            stored["desc"]=stored["desc_documental"]
            stored["qty_confirmed_at"]="2026-11-24"
            stored.pop("desc_normalizacion",None)
            self.db.execute("UPDATE records SET data=? WHERE id=?",(json.dumps(stored),rid))
        return lot,rid,stored

    def test_pendiente_antiguo_propuesta_en_no_y_persistencia_con_si(self):
        lot,rid,original=self.old_pending()
        view=self.view(lot)
        self.assertEqual(view["entries"][rid]["data"]["desc"],"Boyas")
        status_before=self.db.execute("SELECT data,version,status FROM records WHERE id=?",(rid,)).fetchone()
        self.assertEqual(json.loads(status_before["data"]),original)
        with patch.dict(os.environ,{"GUIAS_DATA_DIR":str(self.db_path.parent)}):
            app=AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=30)
            app.session_state["active-lot"]=lot
            app.run()
            next(item for item in app.selectbox if item.label == "Patio").set_value("Cardonal")
            next(t for t in app.text_input if t.label=="Nombre").set_value(ACTOR).run()
            next(b for b in app.button if b.label=="No").click().run()
            self.assertFalse(app.exception)
            self.assertTrue(any("Material" in frame.value.columns and "Boyas" in list(frame.value["Material"])
                                for frame in app.dataframe))
            next(b for b in app.button if b.label=="Sí").click().run()
            self.assertFalse(app.exception)
        saved=self.db.execute("SELECT data,status FROM records WHERE id=?",(rid,)).fetchone()
        self.assertEqual(saved["status"],"Aprobado")
        data=json.loads(saved["data"])
        self.assertEqual((data["desc"],data["desc_documental"]),("Boyas","Otros Boyas"))
        for key in ("category","signed","unit","origin","dest","qty_confirmed_at"):
            self.assertEqual(data[key],original[key])
        stamps=self.db.execute("SELECT before_json,after_json FROM audit WHERE record_id=? AND action='aprobar_guía'",(rid,)).fetchone()
        self.assertEqual(json.loads(stamps[0])["data"]["desc"],"Otros Boyas")
        self.assertEqual(json.loads(stamps[1])["data"]["desc"],"Boyas")
        self.db.close()
        self.db=store.connect_existing(self.db_path)
        with closing(load_workbook(BytesIO(store.review_excel(self.view(lot)["entries"].values())))) as book:
            rows=list(book.active.values)
        self.assertEqual(rows[0],EXPECTED)
        self.assertEqual(rows[1][4:7],("Boyas","990381",4))

    def test_correccion_manual_de_otros_legitimo_se_conserva(self):
        lot,rid,_=self.old_pending()
        row=self.view(lot)["entries"][rid]["row"]
        store.change(self.db,rid,row["version"],ACTOR,{"desc":"Otros repuestos del taller"})
        saved=self.view(lot)["entries"][rid]["data"]
        self.assertEqual(saved["desc"],"Otros repuestos del taller")
        self.assertEqual(saved["desc_source"],"Manual")
        self.assertEqual(saved["desc_documental"],"Otros Boyas")

    def test_aprobado_preexistente_conserva_texto_y_version(self):
        lot,rid,original=self.old_pending()
        with self.db:
            self.db.execute("UPDATE records SET status='Aprobado' WHERE id=?",(rid,))
        before=self.db.execute("SELECT * FROM records WHERE id=?",(rid,)).fetchone()
        self.assertEqual(self.view(lot)["entries"][rid]["data"]["desc"],"Otros Boyas")
        self.assertEqual(tuple(before),tuple(self.db.execute("SELECT * FROM records WHERE id=?",(rid,)).fetchone()))

    def test_nueva_carga_guarda_contexto_sin_quitar_dos_otros(self):
        lot=self.load([("19999","Otros Otros repuestos",3,"UN")])
        row,=self.view(lot)["entries"].values()
        data=json.loads(row["row"]["data"])
        self.assertEqual(data["desc"],"Otros repuestos")
        self.assertEqual(data["desc_raw"],"Otros Otros repuestos")
        self.assertEqual(row["data"]["desc"],"Otros repuestos")
        self.assertIn("codigo",data["desc_normalizacion"])
