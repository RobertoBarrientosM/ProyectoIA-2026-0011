"""History search, page bindings and state isolation on synthetic SQLite databases."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from threading import Barrier
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from engine import page_inputs
from guide_search import DocumentMatch, MatchedPage, connect_search, load_matched_page, parse_folios, search_guides
from inicializar import initialize
from service import process
import store
from test_v07 import synthetic_pdf
from test_v09 import ANA, page, workbook_rows

ROOT = Path(__file__).resolve().parents[1]


class HistoricalSearchTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-busqueda-")
        self.addCleanup(folder.cleanup)
        settings = patch.dict(os.environ, {"GUIAS_DATA_DIR": folder.name})
        settings.start()
        self.addCleanup(settings.stop)
        self.path = initialize()
        self.writer = store.connect_existing(self.path)
        self.reader = connect_search(self.path)
        self.addCleanup(self.writer.close)
        self.addCleanup(self.reader.close)
        self.lot = store.new_lot(self.writer, "Guías inventadas", "origen-sintético", ANA)
        self.other_lot = store.new_lot(self.writer, "Copias inventadas", "copia-sintética", ANA)
        document = synthetic_pdf([page(639109), page(9767)])
        self.first_png, self.second_png = (png for _,png,_ in page_inputs("lote.pdf",document))
        self.first = self.insert(self.lot, "Varias guías.pdf", 1, "639109", self.first_png,
                                 materials=("Boyas","Contrapeso"), status="Aprobado")
        self.second = self.insert(self.lot, "Varias guías.pdf", 2, "9767", self.second_png)
        self.last = self.insert(self.lot, "Varias guías.pdf", 3, "639109", self.second_png)
        self.repeat = self.insert(self.other_lot, "Otro documento.pdf", 1, "639109", self.second_png)
        self.missing_image = self.insert(self.lot, "Sin imagen.pdf", 1, "535606", None)
        self.insert(self.lot, "Folios exactos.pdf", 1, "00042", self.first_png)
        self.insert(self.lot, "Folios exactos.pdf", 2, "42", self.second_png)
        self.insert(self.lot, "Folios exactos.pdf", 3, "1639109", self.second_png)

    def insert(self, lot, file, number, folio, png, *, materials=("Boyas",), status="Pendiente", note=None):
        with self.writer:
            pid=self.writer.execute("INSERT INTO pages(lot,source,number,digest,image,note) VALUES (?,?,?,?,?,?)",
                                    (lot,file,number,file,png,note if note is not None else f"GD leída: {folio}")).lastrowid
            data={"gd":folio,"date":"2026-11-24","origin":"Centro Ensayo","dest":"Patio Cardonal",
                  "signed":4,"unit":"UN","category":"Boyas"}
            self.writer.executemany("INSERT INTO records(page_id,data,status) VALUES (?,?,?)",
                                    [(pid,json.dumps(data | {"desc":name}),status) for name in materials])
        return pid

    def snapshot(self):
        return {table:[tuple(row) for row in self.writer.execute(f"SELECT * FROM {table} ORDER BY rowid")]
                for table in ("lots","pages","records","audit","document_exceptions","excel_files")}

    def app(self):
        app=AppTest.from_file(str(ROOT/"app"/"app.py"),default_timeout=35)
        app.session_state["requested-tab"]="Buscar guías"
        return app

    def submit(self, app, query):
        app.text_area[0].set_value(query)
        next(control for control in app.button if control.label=="Buscar").click().run()
        self.assertFalse(app.exception)

    def test_separators_prefix_blanks_duplicates_and_leading_zeroes(self):
        self.assertEqual(parse_folios(" ; GD 639109;;\n 9767 ; gd535606 ; 639109\n GD00042 ; ;"),
                         (("639109","9767","535606","00042"),()))
        self.assertEqual(parse_folios(" 123 456 ; 639109; xyz; 42% ; xyz"),(("639109",),("123 456","xyz","42%")))
        self.assertEqual(parse_folios(" ; \n"),((),()))

    def test_requested_input_formats(self):
        cases = {
            "639109": ("639109",),
            "639109; 9767": ("639109", "9767"),
            "639109 - 9767": ("639109", "9767"),
            "639109; 9767 - 535606": ("639109", "9767", "535606"),
            "000052": ("000052",),
            "639109\r\n9767\n535606": ("639109", "9767", "535606"),
            " ; GD 639109 - gd9767 ; 639109\n GD000052 ;": ("639109", "9767", "000052"),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_folios(text), (expected, ()))

    def test_hyphen_requires_spaces_on_both_sides(self):
        original = ("639109-9767", "639109 -9767", "639109- 9767", "639109\t-\t9767")
        self.assertEqual(parse_folios(";".join(original)), ((), original))
        self.assertEqual(parse_folios("639109  -  -  9767"), (("639109", "9767"), ()))
        self.assertEqual(parse_folios("639109 -\n9767"), (("9767",), ("639109 -",)))

    def test_search_form_submits_single_and_mixed_folios(self):
        app = self.app().run()
        self.submit(app, "9767")
        self.assertEqual(app.session_state["guide-search-query"][1], ("9767",))
        selection = next(widget for widget in app.selectbox if widget.label == "Coincidencia")
        self.assertEqual(selection.value.folio, "9767")
        self.submit(app, "GD 639109; 9767 - 535606\n00042")
        self.assertEqual(app.session_state["guide-search-query"][1], ("639109", "9767", "535606", "00042"))
        shown = app.dataframe[0].value
        self.assertEqual(set(shown["GD"]), {"639109", "9767", "535606", "00042"})

    def test_existing_missing_and_nearby_folios_stay_distinct(self):
        results=search_guides(self.reader,("00042","999999"))
        self.assertEqual({match.folio for match in results},{"00042"})
        plain=search_guides(self.reader,("42",))
        self.assertEqual({page.number for pages in plain.values() for page in pages},{2})
        matches=search_guides(self.reader,("639109",))
        self.assertEqual({match.folio for match in matches},{"639109"})
        self.assertEqual(search_guides(self.reader,("63910",)),{})

    def test_batch_returns_every_document_and_keeps_material_rows(self):
        result=search_guides(self.reader,("639109","9767","535606"))
        self.assertEqual(len(result),4)
        first,= [ref for ref in result if ref.folio=="639109" and ref.lot==self.lot]
        pages=result[first]
        self.assertEqual({p.number for p in pages},{1,3})
        forms=pages[MatchedPage(self.first,1)]
        self.assertEqual([row["material"] for row in forms],["Boyas","Contrapeso"])
        self.assertEqual({row["status"] for row in forms},{"Aprobado"})
        last=MatchedPage(self.last,3)
        self.assertEqual(load_matched_page(self.reader,first,last),self.second_png)
        self.assertNotEqual(load_matched_page(self.reader,first,last),self.first_png)

    def test_search_query_cannot_read_image_and_connection_cannot_write(self):
        def read_without_png(action, table, column, *_):
            if action==sqlite3.SQLITE_READ and (table,column)==("pages","image"):
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        self.reader.set_authorizer(read_without_png)
        self.assertTrue(search_guides(self.reader,("639109","9767","535606")))
        with self.assertRaisesRegex(sqlite3.OperationalError,"readonly"):
            self.reader.execute("UPDATE records SET status='Eliminado'")
        self.assertEqual(self.writer.execute("SELECT count(*) FROM records WHERE status='Eliminado'").fetchone()[0],0)

    def test_absent_image_and_mismatched_page_do_not_hide_metadata(self):
        wrong = self.insert(self.lot,"Lectura contradictoria.pdf",1,"742000",self.first_png,note="GD leída: 742001")
        result=search_guides(self.reader,("535606","742000","639109"))
        a,= [ref for ref in result if ref.folio=="535606"]
        self.assertIsNone(load_matched_page(self.reader,a,MatchedPage(self.missing_image,1)))
        b,= [ref for ref in result if ref.folio=="742000"]
        self.assertEqual(result[b][MatchedPage(wrong,1)][0]["material"],"Boyas")
        with self.assertRaisesRegex(ValueError,"inequívoca"):
            load_matched_page(self.reader,b,MatchedPage(wrong,1))
        c,= [ref for ref in result if ref.folio=="639109" and ref.lot==self.lot]
        with self.assertRaisesRegex(ValueError,"inequívoca"):
            load_matched_page(self.reader,c,MatchedPage(self.second,2))
        with self.assertRaisesRegex(ValueError,"inequívoca"):
            load_matched_page(self.reader,c,MatchedPage(self.repeat,1))

    def test_page_evidence_without_movements_and_exception_without_page(self):
        with self.writer:
            self.writer.execute("INSERT INTO pages(lot,source,number,digest,image,note) VALUES (?,?,?,?,?,?)",
                                (self.lot,"Hoja sin filas.pdf",1,"evidencia",self.first_png,"GD leída: 777701"))
            self.writer.execute("INSERT INTO document_exceptions(lot,ref,source,gd,detail) VALUES (?,?,?,?,?)",
                                (self.lot,"archivo:Error.pdf","Error.pdf","777702","Archivo incompleto"))
        results=search_guides(self.reader,("777701","777702"))
        known,missing=tuple(results)
        page,=results[known]
        self.assertEqual(load_matched_page(self.reader,known,page),self.first_png)
        self.assertEqual(results[known][page][0]["status"],"Sin movimientos registrados")
        page,=results[missing]
        with self.assertRaisesRegex(ValueError,"inequívoca"):
            load_matched_page(self.reader,missing,page)

    def test_many_page_pdf_targets_page_21_not_neighbor(self):
        specs=[page(977000+i) for i in range(1,25)]
        pdf=synthetic_pdf(specs)
        lot=process(self.writer,"Sintético de 24 páginas.pdf",pdf,ANA)
        result=search_guides(self.reader,("977021",))
        document,=result
        chosen,=result[document]
        self.assertEqual(document.lot,lot)
        self.assertEqual(chosen.number,21)
        expected=next(page_inputs("Sintético de 24 páginas.pdf",pdf,{21}))[1]
        self.assertEqual(load_matched_page(self.reader,document,chosen), expected)
        self.assertEqual(self.writer.execute("SELECT count(*) FROM pages WHERE lot=?",(lot,)).fetchone()[0],24)

    def test_three_readers_keep_independent_queries(self):
        barrier=Barrier(3)
        def look_up(folio):
            with closing(connect_search(self.path)) as db:
                barrier.wait(timeout=8)
                return [(doc.folio,[p.number for p in pages]) for doc,pages in search_guides(db,(folio,)).items()]
        with ThreadPoolExecutor(max_workers=3) as pool:
            self.assertEqual(list(pool.map(look_up,("9767","00042","535606"))),
                             [[("9767",[2])],[("00042",[1])],[("535606",[1])]])

    def test_search_tab_with_actor_does_not_sync_or_write_active_lot(self):
        self.insert(self.lot,"Incidencia no sincronizada.pdf",1,"779900",self.first_png,
                    materials=(),note="GD leída: 779900 | Sin filas recuperadas")
        store.finish_lot(self.writer,self.lot,8,0,ANA)
        original=self.snapshot()
        app=self.app()
        app.session_state["active-lot"]=self.lot
        app.session_state["nombre"]="Ensayo búsqueda"
        app.session_state["patio"]="Cardonal"
        app.run()
        self.submit(app,"GD 639109 ; 9767 ; 535606 ; 999999")
        self.assertTrue(any("Guías no encontradas" in msg.value and "999999" in msg.value
                            for msg in app.warning))
        self.assertEqual(app.get("bidi_component"),[])
        destination=DocumentMatch("639109",self.lot,"Varias guías.pdf","Varias guías.pdf")
        next(item for item in app.selectbox if item.label=="Coincidencia").set_value(destination).run()
        next(control for control in app.button if control.label=="Visualizar").click().run()
        self.assertFalse(app.exception)
        viewer,=app.get("bidi_component")
        self.assertEqual(viewer.proto.bytes,self.first_png)
        self.assertEqual(app.session_state["active-lot"],self.lot)
        self.assertEqual(self.snapshot(),original)
        rows=workbook_rows(store.review_excel(store.review_snapshot(self.writer,self.lot)["entries"].values()))
        self.assertEqual(len(rows),2)
        self.assertTrue(all(len(row)==12 for row in rows))

    def test_tab_retains_query_page_and_name_without_sharing_with_second_session(self):
        first,second=self.app().run(),self.app().run()
        self.submit(first,"639109")
        destination=DocumentMatch("639109",self.lot,"Varias guías.pdf","Varias guías.pdf")
        next(item for item in first.selectbox if item.label=="Coincidencia").set_value(destination).run()
        chosen=next(item for item in first.selectbox if item.label=="Página vinculada")
        chosen.set_value(MatchedPage(self.last,3)).run()
        next(control for control in first.button if control.label=="Visualizar").click().run()
        self.assertEqual(first.get("bidi_component")[0].proto.bytes,self.second_png)
        self.submit(second,"535606")
        next(control for control in second.button if control.label=="Visualizar").click().run()
        self.assertTrue(any("no tiene una imagen guardada" in msg.value for msg in second.info))
        self.assertFalse(second.get("bidi_component"))
        first.session_state["requested-tab"]="Cargar guías"
        first.run()
        first.session_state["requested-tab"]="Buscar guías"
        first.run()
        self.assertEqual(first.text_area[0].value,"639109")
        self.assertEqual(next(item for item in first.selectbox if item.label=="Página vinculada").value,
                         MatchedPage(self.last,3))
        self.assertEqual(first.get("bidi_component")[0].proto.bytes,self.second_png)
