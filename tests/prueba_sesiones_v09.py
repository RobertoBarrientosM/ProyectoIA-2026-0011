"""Windows end-to-end pilot with separate real Streamlit sessions on loopback."""
from base64 import b64decode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from http.cookiejar import CookieJar
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from threading import Barrier
from time import monotonic, sleep
from urllib.error import URLError
from urllib.parse import urljoin
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener
from uuid import uuid4

import psutil
from streamlit.proto.BackMsg_pb2 import BackMsg
from streamlit.proto.ForwardMsg_pb2 import ForwardMsg
from streamlit.web.server.starlette.starlette_routes import XSRF_COOKIE_NAME
from websockets.sync.client import connect

from inicializar import initialize
from store import connect_existing, new_lot
from test_v07 import synthetic_pdf
from test_v09 import ANA, ELENA, LUIS, page, scanned, workbook_rows

ROOT = Path(__file__).resolve().parents[1]
ORIGIN = "http://127.0.0.1:8509"


class StreamlitSession:
    def __init__(self, stack):
        cookies = CookieJar()
        self.http = build_opener(ProxyHandler({}), HTTPCookieProcessor(cookies))
        with self.http.open(ORIGIN+"/_stcore/health", timeout=5) as response:
            assert response.status == 200
            response.read()
        self.xsrf = next(cookie.value for cookie in cookies if cookie.name == XSRF_COOKIE_NAME)
        self.ws = stack.enter_context(connect(
            "ws://127.0.0.1:8509/_stcore/stream", origin=ORIGIN, proxy=None, open_timeout=6,
            subprotocols=["streamlit", self.xsrf], max_size=32*1024*1024,
            additional_headers={"Cookie": XSRF_COOKIE_NAME + "=" + self.xsrf},
        ))
        self.id = None
        self.render()

    def receive(self, deadline):
        return ForwardMsg.FromString(self.ws.recv(timeout=max(0, deadline-monotonic())))

    def render(self, *widgets):
        msg = BackMsg()
        msg.rerun_script.SetInParent()
        for widget_id, field, value in widgets:
            widget = msg.rerun_script.widget_states.widgets.add(id=widget_id)
            if field == "upload":
                item, name, size = value
                uploaded = widget.file_uploader_state_value.uploaded_file_info.add(
                    file_id=item.file_id, name=name, size=size)
                uploaded.file_urls.CopyFrom(item)
            else:
                setattr(widget, field, value)
        self.ws.send(msg.SerializeToString())
        deadline = monotonic() + 55
        self.elements = {}
        self.tabs = None
        self.messages = []
        self.transfers = []
        while monotonic() < deadline:
            event = self.receive(deadline)
            kind = event.WhichOneof("type")
            if kind == "new_session":
                self.id = event.new_session.initialize.session_id or self.id
            if kind == "delta":
                delta = event.delta
                if delta.HasField("add_block") and delta.add_block.HasField("tab_container"):
                    self.tabs = delta.add_block.tab_container.id
                if delta.HasField("new_element"):
                    element = delta.new_element
                    field = element.WhichOneof("type")
                    widget = getattr(element, field)
                    if field == "exception" or (field == "alert" and widget.format == widget.ERROR):
                        raise AssertionError(f"Error de interfaz: {widget}")
                    if hasattr(widget, "label"):
                        self.elements[(field, widget.label)] = widget
                    if field in ("markdown", "alert", "text"):
                        self.messages.append(widget.body)
                    if field == "bidi_component" and "excel_de_la_sesion" in widget.component_name:
                        self.transfers.append(json.loads(widget.json))
            if kind == "script_finished":
                if event.script_finished == ForwardMsg.FINISHED_EARLY_FOR_RERUN:
                    self.elements.clear()
                    self.messages.clear()
                    self.transfers.clear()
                    continue
                assert event.script_finished == ForwardMsg.FINISHED_SUCCESSFULLY
                return
        raise TimeoutError("Streamlit no terminó de dibujar la sesión")

    def widget(self, kind, label):
        return self.elements[kind,label]

    def click(self, label):
        control = self.widget("button", label)
        assert not control.disabled, label
        self.render((control.id,"trigger_value",True))

    def choose(self, label, value):
        control = self.widget("selectbox",label)
        assert value in control.options, (label, value, control.options)
        self.render((control.id,"string_value",value))

    def identify(self, actor):
        self.render((self.widget("text_input","Nombre").id,"string_value",str(actor)),
                    (self.widget("selectbox","Patio").id,"string_value",actor.patio))
        assert any(str(actor) + " · " + actor.patio in line for line in self.messages)

    def upload(self, name, pdf):
        outgoing = BackMsg()
        outgoing.file_urls_request.request_id = uuid4().hex
        outgoing.file_urls_request.file_names.append(name)
        self.ws.send(outgoing.SerializeToString())
        deadline = monotonic() + 15
        while True:
            event = self.receive(deadline)
            if event.HasField("file_urls_response") and event.file_urls_response.response_id == outgoing.file_urls_request.request_id:
                item, = event.file_urls_response.file_urls
                break
        boundary = uuid4().hex
        payload = (f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{name}"\r\n'
                   f'Content-Type: application/octet-stream\r\n\r\n').encode() + pdf + f"\r\n--{boundary}--\r\n".encode()
        request = Request(urljoin(ORIGIN, item.upload_url), payload, method="PUT",
                          headers={"Content-Type":f"multipart/form-data; boundary={boundary}", "X-Xsrftoken":self.xsrf})
        with self.http.open(request, timeout=10) as response:
            assert response.status in (200,204)
        upload = self.widget("file_uploader","Guías")
        self.render((upload.id,"upload",(item,name,len(pdf))))
        self.click("Procesar")

    def open_lot(self, lot):
        self.click("Consultar lotes anteriores")
        self.choose("Filtrar lotes por", "Todos los lotes")
        challenge = next(label for label in self.widget("selectbox","Lote anterior").options if label.endswith(" · "+lot[:8]))
        self.choose("Lote anterior", challenge)
        assert any("Lote activo" in text and lot[:8] in text for text in self.messages)

    def download(self):
        self.render((self.tabs,"string_value","Descargar Excel"))
        button = next(label for (kind,label) in self.elements if kind=="button" and label.startswith("Descargar Excel"))
        self.click(button)
        artifact, = self.transfers
        return artifact["name"], b64decode(artifact["xlsx"], validate=True)


def simultaneous(*actions):
    barrier = Barrier(len(actions))
    def invoke(action):
        barrier.wait(12)
        return action()
    with ThreadPoolExecutor(max_workers=len(actions)) as pool:
        return [future.result(timeout=78) for future in [pool.submit(invoke, action) for action in actions]]


def active_local():
    return [x for x in psutil.net_connections("tcp") if x.status=="LISTEN" and x.laddr.port==8509]


def close_server(proc):
    if proc.poll() is None:
        descendants = psutil.Process(proc.pid).children(recursive=True)
        for child in reversed(descendants):
            if ROOT == Path(child.cwd()).resolve() and any(Path(arg).name == "arrancar.py" for arg in child.cmdline()):
                child.terminate()
                child.wait(12)
        if proc.poll() is None:
            proc.terminate()
    proc.wait(12)
    assert not active_local(), "La escucha de prueba siguió abierta"


def launch(env, logfile):
    assert not active_local(), "8509 ocupado"
    with logfile.open("xb") as log:
        proc = subprocess.Popen([sys.executable,"-B","-X","utf8",str(ROOT/"app"/"arrancar.py")], cwd=ROOT, env=env,
                                stdout=log,stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                creationflags=subprocess.CREATE_NO_WINDOW|subprocess.CREATE_NEW_PROCESS_GROUP)
    http = build_opener(ProxyHandler({}))
    try:
        for _ in range(75):
            assert proc.poll() is None, logfile.read_text(encoding="utf8",errors="replace")
            try:
                with http.open(ORIGIN+"/_stcore/health",timeout=2) as response:
                    if response.status==200 and response.read()==b"ok":
                        socket,=active_local()
                        assert socket.laddr.ip=="127.0.0.1"
                        service=psutil.Process(socket.pid)
                        assert proc.pid in ({service.pid} | {p.pid for p in service.parents()})
                        return proc, service.pid
            except URLError:
                sleep(.28)
        raise TimeoutError("No se inició el servidor de ensayo")
    except BaseException:
        close_server(proc)
        raise


def main():
    evidence = ROOT/"evidencia"
    evidence.mkdir(exist_ok=True)
    trace = uuid4().hex[:8]
    env = os.environ.copy()
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="ensayo-servicio-") as directory:
        base = Path(directory)
        env["GUIAS_DATA_DIR"] = directory
        os.environ["GUIAS_DATA_DIR"] = directory
        db_path = initialize()
        proc, pid = launch(env, evidence/f"sesiones-{trace}-arranque.txt")
        try:
            with ExitStack() as stack, closing(connect_existing(db_path)) as db:
                a, b, c = [StreamlitSession(stack) for _ in range(3)]
                assert len({a.id,b.id,c.id}) == 3 and all([a.id,b.id,c.id])
                for session, actor in zip((a,b,c),(ANA,LUIS,ELENA)):
                    session.identify(actor)
                simultaneous(
                    lambda: a.upload("sesion-a.png",scanned(page(975101))),
                    lambda: b.upload("sesion-b.png",scanned(page(975102, "Centro Ensayo", "Patio Álvarez"))),
                )
                print("Dos sesiones cargaron y procesaron OCR en paralelo", flush=True)
                c.upload("sesion-c.pdf",synthetic_pdf([page(975103, "Centro Ensayo", "Patio Lavoz")]))
                simultaneous(*(lambda session=s: session.click("Sí") for s in (a,b,c)))
                assert db.execute("SELECT count(*) FROM records WHERE status='Aprobado'").fetchone()[0]==3
                print("Tres sesiones aprobaron movimientos distintos", flush=True)
                a.click("Nuevo lote")
                a.upload("sesion-compartida.pdf",synthetic_pdf([page(975104)]))
                shared=db.execute("SELECT id FROM lots WHERE name='sesion-compartida.pdf'").fetchone()[0]
                b.open_lot(shared)
                assert a.widget("button","Sí").id==b.widget("button","Sí").id
                c.ws.close()
                simultaneous(lambda: a.click("Sí"),lambda: b.click("Sí"))
                assert db.execute("SELECT count(*) FROM audit WHERE lot=? AND action='aprobar_guía'",(shared,)).fetchone()[0]==1
                assert any("cambió en otra sesión" in msg for session in (a,b) for msg in session.messages)
                print("Una aprobación para la guía compartida y aviso de datos actualizados", flush=True)
                lot_b=db.execute("SELECT id FROM lots WHERE name='sesion-b.png'").fetchone()[0]
                b.open_lot(lot_b)
                output_a, output_b=simultaneous(a.download,b.download)
                assert output_a[0]!=output_b[0] and output_a[1]!=output_b[1]
                rows_a, rows_b=workbook_rows(output_a[1]),workbook_rows(output_b[1])
                assert ([str(row[5]) for row in rows_a],[str(row[5]) for row in rows_b])==(["975104"],["975102"])
                audit=dict(db.execute("SELECT actor,json_extract(after_json,'$.sha256') FROM audit WHERE action='descarga_excel_revision'"))
                assert audit=={str(ANA):hashlib.sha256(output_a[1]).hexdigest(),str(LUIS):hashlib.sha256(output_b[1]).hexdigest()}
                print("Descargas con 12 columnas, dos sesiones separadas y auditoría", flush=True)
                unfinished=new_lot(db,"interrupcion-simulada.pdf","ensayo-reinicio",ELENA)
        finally:
            close_server(proc)
        proc, next_pid=launch(env,evidence/f"sesiones-{trace}-reinicio.txt")
        try:
            with ExitStack() as stack, closing(connect_existing(db_path)) as db:
                resumed=StreamlitSession(stack)
                resumed.identify(ANA)
                resumed.open_lot(shared)
                assert db.execute("SELECT status FROM lots WHERE id=?",(unfinished,)).fetchone()[0]=="Interrumpido"
                assert db.execute("SELECT count(*) FROM records WHERE status='Aprobado'").fetchone()[0]==4
                assert db.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
                assert not db.execute("PRAGMA foreign_key_check").fetchall()
        finally:
            close_server(proc)
    report={"computadores_fisicos":1,"sesiones_streamlit":3,"puerto":8509,"http":200,
            "pid_arranque":pid,"pid_reinicio":next_pid,"cargas_ocr_concurrentes":2,
            "aprobaciones_distintas_concurrentes":3,"aprobaciones_guia_compartida":1,
            "descargas_de_sesion_verificadas":2,"columnas_excel":12,"cierre_de_una_sesion":True,
            "aprobaciones_recuperadas":4,"lote_interrumpido_recuperado":True,"integrity_check":"ok"}
    (evidence/"sesiones-locales.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf8")
    print(json.dumps(report,ensure_ascii=False),flush=True)


if __name__ == "__main__":
    main()
