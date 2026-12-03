"""SQLite persistence. Record updates and audit entries share a transaction."""
import json
import logging
import math
import sqlite3
import re
from collections import defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from material_categories import category_names, classify_material
from inventory_routes import NON_INVENTORY_CLASSES, OUTSIDE_INVENTORY, assess_movement, inventory_effects
from center_catalog import active_catalog
from observation_routes import pending_route, review_routes
from review_confirmation import (header_confirmation_valid, header_review_context, header_snapshot,
                                 manual_emission_required)

from rules import (PATIOS, legacy_material_rule, location, material_rule, movement_type,
                   normalize_unit, normalized, outside_scope, parse_quantity, review_location)
from review_policy import (DOCUMENT, READY, REVIEW, RESIDUAL_CONFIRMATION_SOURCE, blocking_alerts,
                           can_confirm_residual_material, duplicate_candidate, operational_data, positive,
                           quantity_issue, residual_catalog_match, source_line, structure_issue,
                           unit_issue, valid_folio)

HEADERS = ("Fecha", "Origen", "Destino", "Categoría", "Material", "GD", "Cantidad",
           "Transportista", "Solicita", "Obs", "Precio lista", "Ahorro")
KEYS = ("date", "origin", "dest", "category", "desc", "gd", "signed", "carrier",
        "requester", "notes", "price", "saving")
EDITABLE = (*KEYS, "unit")
GUIDE_FIELDS = ("date", "origin", "dest", "carrier")
MATERIAL_FIELDS = ("gd", "desc", "signed", "unit", "category")
SHARED_ALERTS = {"fecha", "patio", "transportista"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def dump(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False)


DATABASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS lots(
  id TEXT PRIMARY KEY, name TEXT, digest TEXT, started TEXT, actor TEXT,
  status TEXT, pages INTEGER DEFAULT 0, errors INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS pages(
  id INTEGER PRIMARY KEY, lot TEXT REFERENCES lots(id), source TEXT,
  number INTEGER, digest TEXT, image BLOB, note TEXT, UNIQUE(lot,source,number));
CREATE TABLE IF NOT EXISTS records(
  id INTEGER PRIMARY KEY, page_id INTEGER REFERENCES pages(id), data TEXT,
  status TEXT, approved_at TEXT, approved_by TEXT, version INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS audit(
  id INTEGER PRIMARY KEY, lot TEXT REFERENCES lots(id), record_id INTEGER,
  time TEXT, actor TEXT, action TEXT, source TEXT, page INTEGER,
  before_json TEXT, after_json TEXT);
CREATE TABLE IF NOT EXISTS document_exceptions(
  id INTEGER PRIMARY KEY, lot TEXT NOT NULL REFERENCES lots(id), ref TEXT NOT NULL,
  page_id INTEGER REFERENCES pages(id), source TEXT NOT NULL, number INTEGER,
  gd TEXT, detail TEXT, resolved_at TEXT, resolved_by TEXT, resolution TEXT,
  UNIQUE(lot,ref));
CREATE INDEX IF NOT EXISTS audit_record_changes ON audit(record_id,id);
CREATE TABLE IF NOT EXISTS excel_files(
  event_id INTEGER PRIMARY KEY REFERENCES audit(id), payload BLOB NOT NULL);
"""


class DatabaseStartupError(RuntimeError):
    """The application cannot safely open its configured SQLite database."""


class ReviewConflict(ValueError):
    """The stored version changed since the operator saw the guide."""


class DuplicateUpload(ValueError):
    """The same byte-identical batch already has a live or successful lot."""

    def __init__(self, lot):
        super().__init__("Este lote idéntico ya está registrado. Puedes consultarlo sin cargarlo otra vez.")
        self.lot = lot


def _verify_journal(db):
    # Avoid the WAL-reset defect in Python's SQLite 3.42.0 on this host.
    if db.execute("PRAGMA journal_mode").fetchone()[0] not in ("delete", "memory"):
        raise DatabaseStartupError(
            "v1.0 necesita una base local con diario DELETE. Prepara una copia nueva de desarrollo."
        )


from local_data import local_database
from technical_log import failure


def connect(path):
    """Open or provision a database explicitly, for setup and test fixtures."""
    db = sqlite3.connect(local_database(path) if path != ':memory:' else path, timeout=20)
    try:
        db.row_factory = sqlite3.Row
        _verify_journal(db)
        db.executescript("PRAGMA foreign_keys=ON;" + DATABASE_SCHEMA)
    except (sqlite3.Error, DatabaseStartupError):
        db.close()
        raise
    return db


def _table_definition(db, name):
    columns = tuple(tuple(row) for row in db.execute("SELECT * FROM pragma_table_xinfo(?)", (name,)))
    foreign_keys = tuple(tuple(row) for row in db.execute("SELECT * FROM pragma_foreign_key_list(?)", (name,)))
    unique_indexes = frozenset(
        (index["partial"], tuple(tuple(row)[1:] for row in
                                db.execute("SELECT * FROM pragma_index_xinfo(?)", (index["name"],))))
        for index in db.execute('SELECT * FROM pragma_index_list(?) WHERE "unique" = 1', (name,))
    )
    return columns, foreign_keys, unique_indexes


@lru_cache(maxsize=1)
def _required_schema():
    with closing(sqlite3.connect(":memory:")) as reference:
        reference.row_factory = sqlite3.Row
        reference.executescript(DATABASE_SCHEMA)
        return {name: _table_definition(reference, name) for name in _user_tables(reference)}


def _user_tables(db):
    return {row[0] for row in db.execute(
        "SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"
    )}


def connect_existing(path):
    """Open an existing local database without creating it or switching its journal mode."""
    path = local_database(path)
    db = None
    try:
        if not path.is_file():
            raise DatabaseStartupError(
                f"No se encontró la base existente en {path}. Revisa GUIAS_DATA_DIR o la carpeta data."
            )
        if not path.stat().st_size:
            raise DatabaseStartupError(f"La base está vacía ({path}). Usa una base de Guías de Patios verificada.")
        db = sqlite3.connect(path.resolve(strict=True).as_uri() + "?mode=rw", uri=True, timeout=20)
        db.row_factory = sqlite3.Row
        expected = _required_schema()
        tables = _user_tables(db)
        if not tables:
            raise DatabaseStartupError(f"La base está vacía ({path}). No contiene las tablas de Guías de Patios.")
        if (tables != expected.keys()
                or any(_table_definition(db, name) != definition for name, definition in expected.items())
                or db.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger' LIMIT 1").fetchone()):
            raise DatabaseStartupError(
                f"La base de {path} no tiene el esquema esperado de Guías de Patios. "
                "Selecciona una base compatible o restaura un respaldo verificado."
            )
        db.execute("PRAGMA foreign_keys=ON")
        _verify_journal(db)
        return db
    except (OSError, RuntimeError, sqlite3.Error) as exc:
        if db is not None:
            db.close()
        if isinstance(exc, DatabaseStartupError):
            raise
        raise DatabaseStartupError(
            f"No se pudo abrir o verificar la base en {path}. Revisa que sea una SQLite de Guías de Patios "
            "y que tengas acceso de lectura y escritura a la carpeta."
        ) from exc


def _event(db, lot, action, actor, *, record_id=None, source=None, page=None,
           before=None, after=None):
    if patio := getattr(actor, "patio", None):
        details = dict(after) if isinstance(after, dict) else {"detalle": after}
        result = ("Error" if action in {"error", "ocr_de_rescate_error", "procesamiento_interrumpido"}
                  or (action == "fin_proceso" and details.get("errores"))
                  else "Omitido" if action in {"archivo_repetido_omitido", "carga_identica_omitida"}
                  else "Registrado")
        after = details | {"contexto_operador": {"patio": patio, "resultado": result}}
    return db.execute("INSERT INTO audit(lot,record_id,time,actor,action,source,page,before_json,after_json) "
               "VALUES(?,?,?,?,?,?,?,?,?)",
               (lot, record_id, now(), actor, action, source, page, dump(before), dump(after))).lastrowid


def event(db, lot, action, actor, **info):
    with db:
        _event(db, lot, action, actor, **info)


def new_lot(db, name, digest, actor):
    lot = uuid4().hex
    duplicate = None
    db.execute("BEGIN IMMEDIATE")
    with db:
        repeated = db.execute("SELECT id,status FROM lots WHERE digest=? ORDER BY rowid DESC", (digest,)).fetchall()
        duplicate = next((row["id"] for row in repeated if row["status"] in ("En proceso", "Procesado")), None)
        if duplicate:
            _event(db, duplicate, "carga_identica_omitida", actor, after={"archivo": name})
        else:
            db.execute("INSERT INTO lots(id,name,digest,started,actor,status) VALUES(?,?,?,?,?,?)",
                       (lot, name, digest, now(), actor, "En proceso"))
            _event(db, lot, "carga", actor, after={"archivo": name, "lotes_previos": [r[0] for r in repeated]})
    if duplicate:
        raise DuplicateUpload(duplicate)
    return lot


def finish_lot(db, lot, pages, errors, actor, *, interrupted=False):
    status = "Interrumpido" if interrupted else "Con errores" if errors else "Procesado"
    with db:
        db.execute("UPDATE lots SET pages=?,errors=?,status=? WHERE id=?", (pages, errors, status, lot))
        _event(db, lot, "fin_proceso", actor, after={"páginas": pages, "errores": errors, "estado": status})


def recover_interrupted(db):
    """Run once at service startup while the exclusive launcher lock is held."""
    db.execute("BEGIN IMMEDIATE")
    with db:
        for lot, in db.execute("SELECT id FROM lots WHERE status='En proceso'").fetchall():
            pages, = db.execute("SELECT count(*) FROM pages WHERE lot=?", (lot,)).fetchone()
            db.execute("UPDATE lots SET status='Interrumpido',pages=?,errors=max(errors,1) WHERE id=?",
                       (pages, lot))
            _event(db, lot, "procesamiento_interrumpido", "Sistema",
                   after={"páginas_conservadas": pages, "motivo": "Reinicio del servicio"})
            _document_exception(db, lot, "Procesamiento del lote", "Sistema",
                                note="La carga se interrumpió. Coteja las páginas conservadas con el lote original.")


def _insert(db, page, data, actor, action):
    data = data | {"movimiento": assess_movement(data), "efectos_inventario": []}
    rid = db.execute("INSERT INTO records(page_id,data,status) VALUES(?,?,'Pendiente')",
                     (page["id"], dump(data))).lastrowid
    _event(db, page["lot"], action, actor, record_id=rid, source=page["source"],
           page=page["number"], after={"data": data, "status": "Pendiente"})
    return rid


def _document_exception(db, lot, source, actor, *, page_id=None, number=None, note=None):
    if note is not None and not isinstance(note, str):
        note = str(note)
    match = re.search(r"GD leída:\s*(\d+)", note or "")
    gd = match[1] if match else None
    ref = f"página:{page_id}" if page_id is not None else f"archivo:{source}"
    inserted = db.execute(
        "INSERT INTO document_exceptions(lot,ref,page_id,source,number,gd,detail) "
        "VALUES(?,?,?,?,?,?,?) ON CONFLICT(lot,ref) DO NOTHING",
        (lot, ref, page_id, source, number, gd, note),
    )
    if inserted.rowcount:
        _event(db, lot, "excepción_documental", actor, source=source, page=number,
               after={"id": inserted.lastrowid, "gd": gd, "motivo": DOCUMENT, "detalle": note})


def register_document_exception(db, lot, source, actor, note):
    with db:
        _document_exception(db, lot, source, actor, note=note)


def sync_document_exceptions(db, lot):
    """Register evidence already present in historical lots without editing their records."""
    with db:
        pages = db.execute(
            "SELECT p.id,p.source,p.number,p.note FROM pages p WHERE p.lot=? "
            "AND NOT EXISTS(SELECT 1 FROM document_exceptions e WHERE e.page_id=p.id) "
            "AND (p.note LIKE '%Sin filas recuperadas%' OR p.note LIKE 'Error OCR:%' OR "
            "p.note LIKE '%documento incompleto%' OR p.note LIKE '%estructura incompleta%' OR "
            "NOT EXISTS(SELECT 1 FROM records r WHERE r.page_id=p.id AND r.status!='Eliminado'))", (lot,),
        ).fetchall()
        for page in pages:
            _document_exception(db, lot, page["source"], "Sistema", page_id=page["id"],
                                number=page["number"], note=page["note"])
        errors = db.execute("SELECT a.source,a.after_json FROM audit a WHERE a.lot=? AND a.action='error' "
                            "AND a.page IS NULL AND a.source IS NOT NULL AND NOT EXISTS("
                            "SELECT 1 FROM document_exceptions e WHERE e.lot=a.lot "
                            "AND e.ref='archivo:'||a.source)", (lot,)).fetchall()
        for error in errors:
            detail = json.loads(error["after_json"])
            _document_exception(db, lot, error["source"], "Sistema",
                                note=detail.get("detalle", detail) if isinstance(detail, dict) else detail)


def documentary_coverage(db, lot):
    """Source coverage is independent of administrative incidence closure."""
    dispositions = {}
    for event in db.execute("SELECT after_json FROM audit WHERE lot=? AND action='resolver_excepción_documental' ORDER BY id", (lot,)):
        value = json.loads(event["after_json"])
        dispositions[value.get("id")] = value.get("disposición")
    incorporated = defaultdict(list)
    states = export_states(db)
    for emission in db.execute("SELECT id,after_json FROM audit WHERE lot=? AND action='generación_excel'", (lot,)):
        if states.get(emission["id"]) == "Incorporado":
            manifest = json.loads(emission["after_json"])
            for rid in manifest.get("registros", ()):
                if data := manifest.get("datos", {}).get(str(rid)):
                    incorporated[rid].append(data)
    output = []
    for item in db.execute("SELECT * FROM document_exceptions WHERE lot=? ORDER BY source,number,id", (lot,)):
        if item["page_id"] is None:
            rows = db.execute("SELECT r.* FROM records r JOIN pages p ON p.id=r.page_id WHERE p.lot=? AND p.source=? AND r.status!='Eliminado'",
                              (lot,item["source"])).fetchall()
        else:
            rows = db.execute("SELECT * FROM records WHERE page_id=? AND status!='Eliminado'", (item["page_id"],)).fetchall()
        approved = sum(row["status"] == "Aprobado" for row in rows)
        included = sum(row["status"] == "Aprobado" and any(
            all(json.loads(row["data"]).get(key) == emitted.get(key) for key in (*KEYS, "unit"))
            for emitted in incorporated.get(row["id"], ())) for row in rows)
        if rows and included == len(rows):
            state = "Recuperada e incorporada"
        elif dispositions.get(item["id"]) == "Excluida con motivo" and item["resolved_at"] and not rows:
            state = "Excluida con motivo"
        elif item["resolved_at"] and not rows:
            state = "Revisada sin movimientos recuperados"
        else:
            state = "Pendiente de conciliación documental"
        output.append({"GD":item["gd"],"Archivo":item["source"],"Página":item["number"],"Estado documental":state,
                       "Movimientos recuperados":len(rows),"Aprobados":approved,"Incorporados":included,
                       "Cierre administrativo":"Sí" if item["resolved_at"] else "No",
                       "Motivo":item["resolution"] or item["detail"], "id":item["id"]})
    return output


def page_coverage(db, lot, snapshot):
    """Compute coverage from persisted evidence and current review decisions."""
    counts = defaultdict(list)
    for entry in snapshot["entries"].values():
        counts[entry["row"]["page_id"]].append(entry)
    exceptions = {i["page_id"]: i for i in snapshot["documents"] if i["page_id"] is not None}
    discarded = set()
    for row in db.execute("SELECT after_json FROM audit WHERE lot=? AND action='resolver_excepción_documental'", (lot,)):
        decision = json.loads(row[0])
        if decision.get("disposición") == "Excluida con motivo":
            discarded.add(decision["id"])
    output = []
    for page in db.execute("SELECT id,source,number FROM pages WHERE lot=? ORDER BY source,number", (lot,)):
        pid = page["id"]
        rows = counts[pid]
        issue = exceptions.get(pid)
        approved = sum(entry["state"] == "Aprobado" for entry in rows)
        external = sum(entry["state"] == OUTSIDE_INVENTORY for entry in rows)
        if not rows:
            excluded = issue and issue["resolved_at"] and issue["id"] in discarded
            state = "Descartada con motivo" if excluded else "Sin movimientos · revisar página"
        elif (issue and not issue["resolved_at"]) or approved + external < len(rows):
            state = "Movimientos pendientes de revisión"
        else:
            state = "Movimientos verificados"
        output.append({"id": pid, "Archivo": page["source"], "Página": page["number"],
                       "Estado": state, "Movimientos": len(rows), "Aprobados": approved, "Directos externos": external,
                       "Motivo": (issue["resolution"] or issue["detail"]) if issue else None})
    return output


def resolve_document(db, lot, exception_id, actor, reason, *, disposition="Revisada sin movimientos recuperados"):
    if disposition not in {"Revisada sin movimientos recuperados", "Excluida con motivo", "Filas cotejadas en la página"}:
        raise ValueError("Elige un estado documental de cierre válido.")
    if not actor.strip() or not reason.strip():
        raise ValueError("Indica el usuario y el motivo para resolver la incidencia.")
    db.execute("BEGIN IMMEDIATE")
    with db:
        stamp = now()
        item = db.execute("SELECT * FROM document_exceptions WHERE lot=? AND id=?", (lot, exception_id)).fetchone()
        if not item:
            raise ValueError("La incidencia no pertenece al lote.")
        has_rows = db.execute("SELECT 1 FROM records r JOIN pages p ON p.id=r.page_id "
                              "WHERE p.lot=? AND p.source=? AND (? IS NULL OR p.id=?) "
                              "AND r.status!='Eliminado' LIMIT 1",
                              (lot,item["source"],item["page_id"],item["page_id"])).fetchone()
        if disposition == "Filas cotejadas en la página" and (not has_rows or not item["page_id"]):
            raise ValueError("No hay filas recuperadas en esta página para cotejar.")
        if disposition == "Excluida con motivo" and has_rows:
            raise ValueError("La guía contiene movimientos: concilia sus filas antes de excluir el documento.")
        before = {"id": exception_id, "estado": "Abierta"}
        if item["resolved_at"]:
            last = db.execute("SELECT after_json FROM audit WHERE lot=? AND action='resolver_excepción_documental' "
                              "AND json_extract(after_json,'$.id')=? ORDER BY id DESC LIMIT 1", (lot, exception_id)).fetchone()
            if (disposition != "Excluida con motivo" or not last
                    or json.loads(last[0]).get("disposición") != "Revisada sin movimientos recuperados"):
                raise ValueError("La incidencia ya se resolvió.")
            before = json.loads(last[0])
        db.execute("UPDATE document_exceptions SET resolved_at=?,resolved_by=?,resolution=? WHERE lot=? AND id=?",
                   (stamp, actor, reason.strip(), lot, exception_id))
        _event(db, lot, "resolver_excepción_documental", actor, source=item["source"], page=item["number"],
               before=before,
               after={"id": exception_id, "estado": "Resuelta", "motivo": reason.strip(), "fecha": stamp, "disposición": disposition})


def save_page(db, lot, source, number, digest, preview, rows, note, actor):
    with db:
        pid = db.execute("INSERT INTO pages(lot,source,number,digest,image,note) VALUES(?,?,?,?,?,?)",
                         (lot, source, number, digest, preview, note)).lastrowid
        page = {"id": pid, "lot": lot, "source": source, "number": number}
        if not rows or any(marker in (note or "").lower()
                           for marker in ("documento incompleto", "estructura incompleta")):
            _document_exception(db, lot, source, actor, page_id=pid, number=number, note=note)
        for r in rows:
            r = operational_data(r)
            if "issues" in r:
                r["ocr_issues"] = r.pop("issues")
            r.setdefault("unit_raw", r.get("unit"))
            r["unit"] = normalize_unit(r.get("unit")) or r.get("unit")
            _insert(db, page, r, actor, "extracción")


def add_record(db, page_id, actor):
    with db:
        page = db.execute("SELECT * FROM pages WHERE id=?", (page_id,)).fetchone()
        return _insert(db, page, {}, actor, "alta_manual")


def records(db, lot):
    return db.execute("SELECT r.*,p.source,p.number,p.lot,p.digest FROM records r "
                      "JOIN pages p ON p.id=r.page_id WHERE p.lot=? ORDER BY p.id,r.id", (lot,)).fetchall()


def _folio(data):
    return str(data.get("gd") or "").strip().lstrip("0")


def export_states(db):
    states = {}
    for row in db.execute("SELECT action,json_extract(after_json,'$.emisión') AS emission FROM audit "
                          "WHERE action IN ('incorporación_confirmada','emisión_no_incorporada') ORDER BY id"):
        states[row["emission"]] = ("Incorporado" if row["action"] == "incorporación_confirmada"
                                   else "Sin incorporación")
    return states


def emission_rows(db):
    """Read the values archived at emission, including older audit manifests."""
    return db.execute(
        "SELECT r.*,p.source,p.number,p.lot,p.digest,generation.id AS emission, "
        "COALESCE(json_extract(generation.after_json,'$.datos.\"'||manifest.value||'\"'), "
        "(SELECT json_extract(change.after_json,'$.data') FROM audit change "
        "WHERE change.record_id=manifest.value AND change.id<generation.id "
        "AND json_type(change.after_json,'$.data')='object' ORDER BY change.id DESC LIMIT 1)) AS emitted_data "
        "FROM audit generation,json_each(generation.after_json,'$.registros') manifest "
        "JOIN records r ON r.id=manifest.value JOIN pages p ON p.id=r.page_id "
        "WHERE generation.action='generación_excel' AND manifest.type='integer'"
    ).fetchall()


def _duplicate_context(db, lot=None):
    exports = defaultdict(list)
    states = export_states(db) if lot is None else {}
    history = emission_rows(db) if lot is None else ()
    for item in history:
        status = states.get(item["emission"], "Excel generado")
        if status != "Sin incorporación":
            data = json.loads(item["emitted_data"] or item["data"])
            exports[item["id"]].append((data, status, item["emission"]))
    active = []
    index = defaultdict(list)
    source_rows = records(db, lot) if lot is not None else db.execute(
        "SELECT r.*,p.source,p.number,p.lot,p.digest FROM records r "
        "JOIN pages p ON p.id=r.page_id ORDER BY p.id,r.id")
    for row in source_rows:
        data = json.loads(row["data"])
        if row["status"] == "Pendiente":
            data = operational_data(data)
        if row["status"] != "Eliminado":
            active.append((row, data))
            index[_folio(data)].append((row, data, row["status"]))
            if line := source_line(row, data):
                index[line].append((row, data, row["status"]))
        for original, status, emission in exports.get(row["id"], ()):
            archived = dict(row) | {"emission": emission}
            index[_folio(original)].append((archived, original, status))
            if line := source_line(row, original):
                index[line].append((archived, original, status))
    return active, index, exports


def _matches(row, data, index):
    folio = _folio(data)
    matches = {}
    priority = {"Coincidencia histórica": 0, "Duplicado del lote": 1,
                "Aprobado": 2, "Excel generado": 3, "Incorporado": 4}
    candidates = index.get(folio, ()) if folio else ()
    candidates = [*candidates, *index.get(source_line(row, data), ())]
    for other, candidate, status in candidates:
        match = duplicate_candidate(row, data, other, candidate)
        if match:
            same_lot = row["lot"] == other["lot"]
            kind = status if status in ("Aprobado", "Excel generado", "Incorporado") else (
                "Duplicado del lote" if same_lot else "Coincidencia histórica"
            )
            if other["id"] not in matches or priority[kind] > priority[matches[other["id"]]["Tipo"]]:
                matches[other["id"]] = match | {"Tipo": kind, "Lote": other["lot"][:8],
                                               "Ámbito": "Este lote" if same_lot else "Otro lote",
                                               "Emisión": dict(other).get("emission")}
    return list(matches.values())


def duplicate_matches(db, row, data):
    _, index, _ = _duplicate_context(db, row["lot"])
    return _review_matches(db, row, data, index)


def _review_matches(db, row, data, index):
    from operator_actions import unresolved_matches
    return unresolved_matches(db, row, data, _matches(row, data, index))


def _protected_match(matches):
    return any(match["Tipo"] in ("Aprobado", "Excel generado", "Incorporado") for match in matches)


def document_blocked(db, row):
    return db.execute("SELECT 1 FROM document_exceptions WHERE lot=? AND resolved_at IS NULL "
                      "AND (page_id=? OR (page_id IS NULL AND source=?))",
                      (row["lot"], row["page_id"], row["source"])).fetchone() is not None


def _guide_groups(entries, documents):
    issuers = defaultdict(set)
    for entry in entries.values():
        data = entry["data"]
        if valid_folio(data.get("gd")) and data.get("issuer"):
            issuers[_folio(data)].add(data["issuer"])
    groups = defaultdict(lambda: {"entries": [], "documents": []})
    for entry in entries.values():
        data, row = entry["data"], entry["row"]
        folio = _folio(data) if valid_folio(data.get("gd")) else None
        if folio and len(issuers[folio]) < 2:
            key = ("gd", folio)
        elif folio and data.get("issuer"):
            key = ("gd", folio, data["issuer"])
        else:
            key = ("page", row["page_id"])
        groups[key]["entries"].append(entry)
    for item in documents:
        folio = (item["gd"] or "").lstrip("0")
        key = ("gd", folio) if folio and len(issuers[folio]) < 2 else (
            ("page", item["page_id"]) if item["page_id"] else ("doc", item["id"])
        )
        groups[key]["documents"].append(item)
    return groups


def guide_document_dates(group):
    """Immutable extraction evidence; editing the shared operational date cannot erase it."""
    dates = {item["date"] for item in group.get("document_date_history", ())}
    for entry in group["entries"]:
        data = entry["data"]
        if data.get("date_emission_document"):
            dates.add(data["date_emission_document"])
        dates.update(item["iso"] for item in data.get("date_evidence", ())
                     if item.get("role") == "emission" and item.get("iso"))
    return dates


def attach_document_date_history(db, lot, groups):
    """Keep contradictory source versions visible even after one row is excluded."""
    for row in records(db, lot):
        data = json.loads(row["data"])
        if not data.get("date_emission_document") or not valid_folio(data.get("gd")):
            continue
        folio = _folio(data)
        for key, group in groups.items():
            if key[:2] == ("gd", folio) and (len(key)<3 or key[2] == data.get("issuer")):
                item = {"date": data["date_emission_document"], "source": row["source"],
                        "page": row["number"], "status": row["status"], "id": row["id"]}
                group.setdefault("document_date_history", []).append(item)
    return groups


def document_date_resolution_valid(data, dates):
    resolution = data.get("date_conflict_resolution") or {}
    return (bool(resolution.get("reason") and resolution.get("actor"))
            and set(resolution.get("document_dates", ())) == dates
            and resolution.get("chosen") == data.get("date"))


def guide_document_choices(group):
    """Return only supported alternatives for unresolved guide conflicts."""
    entries = group["entries"]
    dates = guide_document_dates(group)
    choices = {}
    if len(dates) > 1 and not all(document_date_resolution_valid(e["data"], dates) for e in entries):
        choices["date"] = sorted(dates)
    if review_routes(entries)[0]:
        return choices
    for field in ("origin", "dest"):
        values = {review_location(e["data"].get(field)) for e in entries} - {None, ""}
        documented = set()
        for entry in entries:
            data = entry["data"]
            if field == "dest" and data.get("documentary_route_conflict"):
                resolution = data.get("route_conflict_resolution") or {}
                if (not resolution.get("actor") or resolution.get("origin") != data.get("origin")
                        or resolution.get("dest") != data.get("dest")):
                    documented.update(review_location(value) for value in data["documentary_route_conflict"] if value)
            if field == "origin" and not data.get("origin") and data.get("emission_place_conflict"):
                documented.update(text for key in ("emission_place_raw", "emission_place_reread")
                                  if (text := data.get(key)))
        values = documented or values
        unique = {normalized(value): value for value in sorted(values)}
        if len(unique) > 1:
            choices[field] = list(unique.values())
    return choices


def _shared_conflicts(group):
    alerts = {}
    for field, key, label in (("date", "fecha", "fecha"), ("origin", "patio", "origen"),
                              ("dest", "patio", "destino"), ("carrier", "transportista", "transportista")):
        values = {normalized(entry["data"].get(field)) for entry in group["entries"]}
        if len(values - {""}) > 1:
            message = f"La guía tiene valores distintos en {label}."
            alerts[key] = f"{alerts[key]} {message}" if key in alerts else message
    documentary_dates = guide_document_dates(group)
    if len(documentary_dates) > 1 and not all(
            document_date_resolution_valid(entry["data"], documentary_dates) for entry in group["entries"]):
        alerts["fecha"] = "Fechas de emisión documentales contradictorias: " + ", ".join(
            date.fromisoformat(value).strftime("%d-%m-%Y") for value in sorted(documentary_dates)
        ) + ". Requiere resolución documentada; el cotejo del encabezado no resuelve el conflicto."
    return alerts


def _check_page_folio(note, expected):
    folio = re.search(r"GD leída:\s*(\d+)", note or "")
    if folio and folio[1].lstrip("0") != expected:
        raise ValueError(f"La página indica GD {folio[1]} y seleccionaste GD {expected}. "
                         "Coteja la asociación del PDF antes de guardar.")


def guide_page(db, lot, key, group, page_id, *, include_image=True):
    """Verify the selection against the persisted source, including its OCR folio."""
    sources = {(entry["row"]["source"], entry["row"]["number"]) for entry in group["entries"]
               if entry["row"]["page_id"] == page_id}
    sources.update((item["source"], item["number"]) for item in group["documents"]
                   if item["page_id"] == page_id)
    columns = "*" if include_image else "id,lot,source,number,digest,note"
    page = db.execute(f"SELECT {columns} FROM pages WHERE lot=? AND id=?", (lot, page_id)).fetchone()
    if page is None or sources != {(page["source"], page["number"])}:
        raise ValueError("La página no corresponde a esta guía. Vuelve a seleccionarla antes de guardar.")
    if key[0] == "gd":
        _check_page_folio(page["note"], key[1])
    return page


def guide_needs_review(group):
    return (any(entry["state"] == REVIEW for entry in group["entries"])
            or any(not item["resolved_at"] for item in group["documents"]))


def review_snapshot(db, lot, unit_catalog=None, *, guided_reopen=None):
    documents = db.execute("SELECT * FROM document_exceptions WHERE lot=? ORDER BY id", (lot,)).fetchall()
    open_documents = [item for item in documents if not item["resolved_at"]]
    page_blocks = {item["page_id"] for item in open_documents if item["page_id"] is not None}
    file_blocks = {item["source"] for item in open_documents if item["page_id"] is None}
    active, index, _ = _duplicate_context(db, lot)
    entries = {}
    for row, data in active:
        matches = _review_matches(db, row, data, index)
        if guided_reopen is not None and guide_reopened_for(data, lot, guided_reopen):
            data = {field: value for field, value in data.items()
                    if field not in {"requires_individual_review", "guide_reopen_context"}}
        movement = (data.get("movimiento") if row["status"] == "Aprobado" else None) or assess_movement(data)
        alerts = blocking_alerts(data, incomplete=row["page_id"] in page_blocks or row["source"] in file_blocks,
                                 unit_catalog=unit_catalog, movement=movement,
                                 check_residual=row["status"] == "Pendiente")
        if _protected_match(matches):
            alerts["duplicados"] = "Coincide con un movimiento ya aprobado de este lote."
        elif row["status"] == "Pendiente" and any(m["Tipo"] == "Duplicado del lote" for m in matches):
            alerts["duplicados"] = "Posible duplicado dentro del lote. Coteja si es una copia."
        entries[row["id"]] = {"row": row, "data": data, "alerts": alerts, "duplicates": matches,
                              "movement": movement,
                              "inventory_effects": data.get("efectos_inventario", []) if row["status"] == "Aprobado" else []}
    groups = attach_document_date_history(db, lot, _guide_groups(entries, documents))
    ready = {}
    for group in groups.values():
        shared = _shared_conflicts(group)
        for entry in group["entries"]:
            row, alerts = entry["row"], entry["alerts"]
            alerts.update(shared)
            state = row["status"]
            if state == "Pendiente":
                state = REVIEW if alerts else (
                    OUTSIDE_INVENTORY if entry["movement"]["clase"] in NON_INVENTORY_CLASSES else READY
                )
            if state == READY:
                ready[row["id"]] = row["version"]
            entry.update(state=state, can_export=state == "Aprobado" and not alerts,
                         confidence="Requiere cotejo" if alerts else "Alta según reglas")
    folios = {str(data["gd"]).strip().lstrip("0") for _, data in active if valid_folio(data.get("gd"))}
    for page in db.execute("SELECT note FROM pages WHERE lot=?", (lot,)):
        match = re.search(r"GD leída:\s*(\d+)", page["note"] or "")
        if match and valid_folio(match[1]):
            folios.add(match[1].lstrip("0"))
    docs_count = len({("gd", item["gd"]) if item["gd"] else ("incidencia", item["id"])
                      for item in open_documents})
    review_count = sum(e["state"] == REVIEW for e in entries.values())
    interventions = sum(guide_needs_review(group) for group in groups.values())
    return {"entries": entries, "ready": ready, "documents": documents, "open_documents": open_documents,
            "guides": len(folios), "document_count": docs_count, "review_count": review_count,
            "pending_count": review_count + docs_count, "groups": groups, "interventions": interventions,
            "quantity_count": sum(e["state"] == REVIEW and "cantidad" in e["alerts"] for e in entries.values())}


def _write_record(db, row, old, data, actor, action, status, stamp=None, user=None, **audit):
    movement = assess_movement(data)
    data = data | {"movimiento": movement, "efectos_inventario": inventory_effects(data, movement, status)}
    db.execute("UPDATE records SET data=?,status=?,approved_at=?,approved_by=?,version=version+1 WHERE id=?",
               (dump(data), status, stamp, user, row["id"]))
    _event(db, row["lot"], action, actor, record_id=row["id"], source=row["source"], page=row["number"],
           before={"data": old, "status": row["status"], "fecha": row["approved_at"], "usuario": row["approved_by"]},
           after={"data": data, "status": status, "fecha": stamp, "usuario": user, **audit})


def approve_batch(db, lot, expected, actor, *, confirmed=False, unit_catalog=None):
    if not actor.strip() or not confirmed or not expected:
        raise ValueError("Identifícate y confirma una selección de movimientos sin alertas.")
    sync_document_exceptions(db, lot)
    db.execute("BEGIN IMMEDIATE")
    with db:
        view = review_snapshot(db, lot, unit_catalog)
        if view["ready"] != expected:
            raise ValueError("Cambió la selección o aparecieron alertas. Revisa y confirma de nuevo.")
        stamp = now()
        for rid in expected:
            entry = view["entries"][rid]
            row = entry["row"]
            _write_record(db, row, json.loads(row["data"]), entry["data"], actor, "aprobar_masivo",
                          "Aprobado", stamp, actor, método="Aprobación masiva",
                          posibles_duplicados=entry["duplicates"])
        _event(db, lot, "resumen_aprobación_masiva", actor,
               after={"registros": list(expected), "cantidad": len(expected), "fecha": stamp,
                      "movimientos_en_revisión": view["review_count"],
                      "guías_incompletas": view["document_count"]})
        return list(expected)


def clean(field, value):
    if value is None or value == "" or (isinstance(value, float) and math.isnan(value)):
        return None
    if field in {"signed", "price", "saving"}:
        number = float(parse_quantity(value)) if field == "signed" else float(str(value).replace(",", "."))
        if not math.isfinite(number):
            raise ValueError(f"Número inválido en {field}")
        return number
    if field == "desc":
        from rules import material_text
        return material_text(str(value).strip())
    if field == "date":
        try:
            raw = str(value).strip()
            if re.fullmatch(r"\d{2}-\d{2}-\d{4}", raw):
                return datetime.strptime(raw, "%d-%m-%Y").date().isoformat()
            return date.fromisoformat(raw).isoformat()
        except ValueError as exc:
            raise ValueError("Ingresa una fecha válida en formato DD-MM-AAAA.") from exc
    text = str(value).strip()
    return (normalize_unit(text) or text) if field == "unit" and text else text or None


def guide_header_impact(group, shared):
    """Resolve equivalent spelling to the approved value and identify true changes."""
    values = {field: clean(field, review_location(value) if field in ("origin", "dest") else value)
              for field, value in shared.items()}
    approved = [entry for entry in group["entries"] if entry["row"]["status"] == "Aprobado"]
    affected, blocked_fields = {}, set()
    for field, value in values.items():
        different = [entry for entry in approved
                     if normalized(entry["data"].get(field)) != normalized(value)]
        if different:
            blocked_fields.add(field)
            for entry in different:
                affected.setdefault(entry["row"]["id"], {})[field] = {
                    "anterior": entry["data"].get(field), "propuesto": value}
        elif approved:
            values[field] = approved[0]["data"].get(field)
    compatible = {field: value for field, value in values.items() if field not in blocked_fields}
    projected = [
        entry["data"] | (compatible if entry["row"]["status"] == "Pendiente" else {})
        for entry in group["entries"]
    ]
    coherent = all(len({normalized(data.get(field)) for data in projected} - {""}) <= 1
                   for field in GUIDE_FIELDS)
    return {"shared": values, "affected": affected, "compatible": compatible, "coherent": coherent}


def guide_reopened_for(data, lot, key):
    return bool(data.get("requires_individual_review")
                and data.get("guide_reopen_context") == {"lot": lot, "guide": list(key)})


def _reopened_data(old):
    data = old.copy()
    data.pop("guide_reopen_context", None)
    data["requires_individual_review"] = True
    for suffix in ("at", "by", "scope", "snapshot"):
        data.pop("header_confirmed_" + suffix, None)
    for prefix in ("qty", "unit", "structure"):
        data.pop(prefix + "_confirmed_at", None)
        data.pop(prefix + "_confirmed_by", None)
    return data


def reopen_guide_approvals(db, lot, key, expected, actor, shared, *, page_id, unit_catalog=None):
    """Explicitly reopen only the affected approvals, in a single audited transaction."""
    if not actor.strip() or not shared or set(shared) - set(GUIDE_FIELDS):
        raise ValueError("Identifícate y completa los datos del encabezado que necesitas corregir.")
    db.execute("BEGIN IMMEDIATE")
    with db:
        group = review_snapshot(db, lot, unit_catalog)["groups"].get(key)
        entries = {entry["row"]["id"]: entry for entry in group["entries"]} if group else {}
        versions = {rid: entry["row"]["version"] for rid, entry in entries.items()}
        if not versions or versions != expected:
            raise ValueError("Cambió la guía. Vuelve a revisarla antes de reabrir movimientos.")
        if not any(entry["row"]["status"] == "Pendiente" for entry in entries.values()):
            raise ValueError("Esta acción se usa en una guía que todavía tiene movimientos pendientes.")
        source = guide_page(db, lot, key, group, page_id)
        affected = guide_header_impact(group, shared)["affected"]
        if not affected:
            raise ValueError("Los cambios actuales no requieren reabrir movimientos.")
        for rid, changes in affected.items():
            row = entries[rid]["row"]
            old = json.loads(row["data"])
            data = _reopened_data(old)
            data["guide_reopen_context"] = {"lot": lot, "guide": list(key)}
            _write_record(db, row, old, data, actor, "reabrir", "Pendiente",
                          justificación="Revisión de aprobados solicitada desde la guía para corregir su encabezado.",
                          guía=key, cambios_propuestos=changes)
            versions[rid] += 1
        _event(db, lot, "reapertura_guía_mixta", actor, source=source["source"], page=source["number"],
               after={"guía": key, "movimientos": list(affected), "cambios_propuestos": affected})
        return {"ids": list(affected), "versions": versions}


def _route_resolution(data, actor, reason, source=None, page=None):
    endpoints = {}
    for field in ("origin", "dest"):
        raw = data[field]
        try:
            endpoint = active_catalog().resolve(raw, issuer=data.get("issuer"), field=field)
        except (ValueError, OSError):
            endpoint = {}
        if not endpoint.get("id"):
            endpoint = {"name": raw, "id": normalized(raw), "kind":"ubicación cotejada"}
        endpoints[field] = endpoint | {"method":"confirmación manual"}
    return {"actor":actor,"at":now(),"reason":reason,
            "source":source or data.get("doc"), "page":page or data.get("page"),
            "origin":data["origin"],"dest":data["dest"],"endpoints":endpoints,
            "control_patio":data.get("control_patio"),"direction":data["direction"]}


def _edit_data(old, edits, actor, *, quantity_confirmed=False, unit_confirmed=False,
               structure_confirmed=False, residual_confirmed=False, validate_existing_amount=True):
    current = operational_data(old)
    data = current | {k: clean(k, v) for k, v in edits.items() if k in EDITABLE}
    for key in ("origin", "dest", "desc"):
        data.setdefault(key + "_raw", old.get(key))
    for key in ("date", "carrier"):
        if key in edits:
            data.setdefault(key + "_raw", old.get(key))
    if {"origin", "dest"} & edits.keys():
        for field in ("origin", "dest"):
            if field in edits:
                data[field] = review_location(data.get(field))
        data["operational_route_source"] = "manual"
    elif not (data.get("route_observation") or data.get("operational_route_source") == "manual"):
        data["origin"], data["dest"] = location(data.get("origin")), location(data.get("dest"))
    data["unit"] = normalize_unit(data.get("unit")) or data.get("unit")
    data["direction"] = (None if data.get("excluded") else
                         movement_type(data["origin"], data["dest"], data.get("recycling_provider")))
    proposed_category, expected_unit = material_rule(data.get("desc"))
    if not data.get("catalog_version") and data.get("desc") == current.get("desc"):
        proposed_category = legacy_material_rule(data.get("desc"))[0]
    if data.get("desc") != current.get("desc"):
        data["desc_source"] = "Manual"
        data.pop("desc_normalizacion", None)
        data.update(classify_material(data.get("desc")))
        data["category_source"] = "Catálogo"
        data.pop("category_confirmed_at", None)
        data.pop("category_confirmed_by", None)
    if "category" in edits and clean("category", edits["category"]) != old.get("category"):
        suggested = classify_material(data.get("desc"))
        data.update(suggested)
        data.setdefault("category_original", old.get("category"))
        data["category_suggested"] = suggested["category"]
        category = clean("category", edits["category"])
        canonical = {normalized(name): name for name in category_names()}
        canonical["por clasificar"] = "Por clasificar"
        category = canonical.get(normalized(category), category)
        if category not in (None, "", "Por clasificar"):
            if category not in category_names():
                raise ValueError("La categoría debe pertenecer al catálogo activo de materiales")
            if category == "Otros" and not residual_confirmed and not residual_catalog_match(
                    data, structure_confirmed=structure_confirmed, quantity_confirmed=quantity_confirmed):
                raise ValueError("Usa Otros solo para una fila cotejada. Si el catálogo no lo reconoce, "
                                 "ratifica la categoría en la revisión de la guía.")
            data.update(category=category, category_status="manual", category_source="Corrección manual",
                        category_confirmed_at=now(), category_confirmed_by=actor)
        else:
            status = "ambiguo" if data.get("category_status") == "ambiguo" else "desconocido"
            data.update(category=category or "Por clasificar", category_status=status,
                        category_reason="Confirma la familia del material")
    if not data.get("category"):
        data["category"] = proposed_category
    if data.get("unit") and (data["unit"] != old.get("unit") or not data.get("unit_source")):
        raw_unit = normalize_unit(data.get("unit_raw"))
        data["unit_source"] = "Leída" if raw_unit and raw_unit == data["unit"] else "Manual"
    amount = data.get("signed")
    if (validate_existing_amount or "signed" in edits) and amount is not None and not positive(amount):
        raise ValueError("La cantidad debe ser mayor que cero. Registra el valor sin signo negativo.")
    for fields, prefix in ((("signed", "gd", "desc"), "qty"), (("unit", "desc", "gd"), "unit"),
                           (("desc", "gd"), "structure")):
        if any((current if k == "desc" else old).get(k) != data.get(k) for k in fields):
            data.pop(prefix + "_confirmed_at", None)
            data.pop(prefix + "_confirmed_by", None)
    if any(current.get(field) != data.get(field) for field in GUIDE_FIELDS):
        for suffix in ("at", "by", "scope", "snapshot"):
            data.pop("header_confirmed_" + suffix, None)
    if current.get("date") != data.get("date"):
        data.pop("date_confirmation", None)
        data["date_source"] = "Edición manual sin cotejo documental"
    if actor.strip():
        checks = ((quantity_confirmed and positive(amount) and quantity_issue(data), "qty"),
                  (unit_confirmed and normalize_unit(data.get("unit")) and
                   unit_issue(data, expected_unit), "unit"),
                  (structure_confirmed and data.get("desc") and valid_folio(data.get("gd")) and
                   structure_issue(data), "structure"))
        for checked, prefix in checks:
            if checked:
                data[prefix + "_confirmed_at"] = now()
                data[prefix + "_confirmed_by"] = actor
        if structure_confirmed:
            data.pop("material_review_pending", None)
            if (data.get("catalog_version") and data.get("category_status") == "desconocido"
                    and data.get("category") == "Por clasificar" and data.get("desc")):
                data.update(category_status="sin_equivalencia_confirmada",
                            category_source="Por clasificar cotejado", category_confirmed_at=now(),
                            category_confirmed_by=actor,
                            category_reason="Descripción cotejada; familia pendiente de equivalencia en el catálogo")
    if residual_confirmed:
        if not actor.strip() or data.get("category") != "Otros" or "Otros" not in category_names():
            raise ValueError("Selecciona Otros en el catálogo activo antes de cotejar la categoría.")
        if not can_confirm_residual_material(data.get("desc")):
            raise ValueError("Identifica el material con la guía. Conserva su familia si el catálogo reconoce una específica.")
        if (not valid_folio(data.get("gd")) or not positive(data.get("signed")) or quantity_issue(data)
                or unit_issue(data, expected_unit) or structure_issue(data) or data.get("material_review_pending")):
            raise ValueError("Coteja el folio, el material, la cantidad y la unidad antes de confirmar Otros.")
        data.update(category_status="manual", category_source=RESIDUAL_CONFIRMATION_SOURCE,
                    category_confirmed_at=now(), category_confirmed_by=actor)
    data["operational_origin"] = data.get("origin")
    data["operational_destination"] = data.get("dest")
    if {"origin", "dest"} & edits.keys():
        origin, dest = data.get("origin"), data.get("dest")
        data["control_patio"] = origin if origin in PATIOS else dest if dest in PATIOS else None
        if data.get("route_observation") and actor and not pending_route(old):
            data["route_observation_resolution"] = _route_resolution(
                data, actor, "Corrección de origen o destino durante la revisión.")
    return data


def _confirmed_emission(data, old, lot, key, page, actor, stamp, evidence):
    return data | {
        "date_source": "Confirmación manual",
        "date_confirmation": {
            "mode": "manual", "actor": actor, "at": stamp, "value": data["date"],
            "evidence": evidence, "scope": {"lot": lot, "guide": list(key)},
            "source": {"file": page["source"], "page": page["number"], "page_id": page["id"],
                       "sha256": page["digest"]},
            "automatic_value": old.get("date_emission_document"),
            "original_readings": old.get("date_evidence", []),
        },
    }


def guide_evidence_fields(entries, shared):
    """Identify edits that disagree with a positive documentary reading."""
    fields = set()
    for entry in entries:
        if entry["row"]["status"] != "Pendiente":
            continue
        data = entry["data"]
        sources = {"date": data.get("date_emission_document")}
        if data.get("documentary_route_conflict") and {"origin", "dest"} & shared.keys():
            resolution = data.get("route_conflict_resolution") or {}
            if any(location(shared.get(field, data.get(field))) != resolution.get(field)
                   for field in ("origin", "dest")):
                fields.add("dest")
        if data.get("emission_place_label_raw"):
            sources["origin"] = data.get("origin_document") or data.get("documentary_origin_proposal")
            printed_destination = location(data.get("destination_document"))
            if printed_destination in PATIOS:
                sources["dest"] = printed_destination
        for field, source in sources.items():
            if not source or field not in shared:
                continue
            try:
                proposed = clean(field, shared[field])
            except ValueError:
                continue
            if field in ("origin", "dest"):
                proposed, source = location(proposed), location(source)
            if proposed and normalized(proposed) not in (normalized(source), normalized(data.get(field))):
                fields.add(field)
    return fields


def confirm_emission_date(db, lot, key, expected, actor, value, evidence, *, page_id, confirmed=False):
    """Record a manual documentary date without relabeling it as an OCR recovery."""
    if not actor.strip() or not confirmed or not evidence.strip():
        raise ValueError("Indica usuario, fecha, evidencia documental y confirma el cotejo manual.")
    iso = clean("date", value)
    if not iso:
        raise ValueError("Completa la fecha cotejada en formato DD-MM-AAAA.")
    db.execute("BEGIN IMMEDIATE")
    with db:
        group = review_snapshot(db, lot)["groups"].get(key)
        current = {e["row"]["id"]: e["row"]["version"] for e in group["entries"]} if group else {}
        if not current or current != expected:
            raise ValueError("Cambió la guía. Recárgala y vuelve a confirmar la fecha.")
        page = guide_page(db, lot, key, group, page_id)
        if len(guide_document_dates(group)) > 1:
            raise ValueError("La guía tiene fechas documentales contradictorias. Resuelve sus versiones con motivo; la confirmación simple no reemplaza ese control.")
        targets = [e for e in group["entries"] if e["row"]["page_id"] == page_id]
        if not targets or any(e["row"]["status"] != "Pendiente" for e in targets):
            raise ValueError("La página debe tener movimientos pendientes. Reabre explícitamente los aprobados antes de confirmar.")
        stamp = now()
        changed = []
        for entry in targets:
            row = entry["row"]
            old = json.loads(row["data"])
            data = _edit_data(old, {"date": iso}, actor, validate_existing_amount=False)
            data = _confirmed_emission(data, old, lot, key, page, actor, stamp, evidence.strip())
            _write_record(db, row, old, data, actor, "confirmación_fecha_emisión", "Pendiente",
                          evidencia=evidence.strip(), valor_confirmado=iso, método="Cotejo manual")
            changed.append(row["id"])
        _event(db, lot, "resumen_confirmación_fecha_emisión", actor,
               source=page["source"], page=page["number"],
               after={"guía": key, "registros": changed, "fecha": iso,
                      "evidencia": evidence.strip(), "método": "Manual; no recuperación automática"})
        return changed


def correct_guide(db, lot, key, expected, actor, shared, materials, confirmed=(), *,
                  approve=False, header_confirmed=False, page_id=None, unit_catalog=None, date_conflict_note="",
                  header_context=None, visible_header=False, documentary_note="", other_source=False,
                  guided_confirmation=False, pending_only=False, residual_confirmed=()):
    """Save a guide header and its material exceptions atomically."""
    if not actor.strip():
        raise ValueError("Identifícate antes de guardar la guía.")
    if pending_only and (not guided_confirmation or approve):
        raise ValueError("Guarda la corrección de los pendientes y luego confírmala con Sí.")
    if set(shared) - set(GUIDE_FIELDS) or any(set(edits) - set(MATERIAL_FIELDS) for edits in materials.values()):
        raise ValueError("La guía contiene campos que no se pueden editar desde esta pantalla.")
    required_context = header_review_context(lot, key, expected)
    if visible_header:
        required_context["page_id"] = page_id
    if header_confirmed and (visible_header or header_context is not None) and header_context != required_context:
        raise ValueError("El cotejo pertenece a otra guía, página, lote o versión. Vuelve a cotejar esta guía.")
    db.execute("BEGIN IMMEDIATE")
    with db:
        group = review_snapshot(db, lot, unit_catalog)["groups"].get(key)
        rows = {entry["row"]["id"]: entry for entry in group["entries"]} if group else {}
        current = {rid: entry["row"]["version"] for rid, entry in rows.items()}
        targets = set(materials) | set(confirmed) | set(residual_confirmed)
        if not current or current != expected or targets - rows.keys():
            raise ReviewConflict("Cambió la guía. Recárgala y vuelve a guardar.")
        if residual_confirmed and (not guided_confirmation or page_id is None or any(
                rows[rid]["row"]["page_id"] != page_id for rid in residual_confirmed)):
            raise ValueError("Confirma Otros en la página del material que estás revisando.")
        if guided_confirmation:
            if any(rows[rid]["row"]["status"] != "Pendiente" for rid in targets):
                raise ValueError("Ese material ya se aprobó. Revísalo nuevamente antes de corregirlo.")
            impact = guide_header_impact(group, shared)
            if pending_only:
                if not (impact["affected"] and impact["coherent"] and (impact["compatible"] or materials)):
                    raise ValueError("Para corregir estos datos juntos, revisa nuevamente los movimientos aprobados.")
                shared = impact["compatible"]
            else:
                if impact["affected"]:
                    raise ValueError("Para cambiar el encabezado, selecciona Revisar nuevamente los aprobados.")
                shared = impact["shared"]
        pages = {entry["row"]["page_id"] for entry in rows.values()}
        if page_id is not None:
            pages.add(page_id)
        source_pages = {pid: guide_page(db, lot, key, group, pid) for pid in pages}
        notes = {pid: page["note"] for pid, page in source_pages.items()}
        changed = []
        stamp = now()
        document_dates = guide_document_dates(group)
        pending_observation, route_alternatives = review_routes(group["entries"])
        route_fields = {"origin", "dest"}
        route_edit = route_fields & shared.keys()
        if pending_observation and route_edit:
            if (route_edit != route_fields or not (guided_confirmation or documentary_note.strip())
                    or not all(clean(field, shared[field]) for field in route_fields)):
                raise ValueError("Coteja el origen y el destino juntos con la página de la guía.")
            selected = tuple(clean(field, shared[field]) for field in ("origin", "dest"))
            if route_alternatives and selected not in route_alternatives:
                raise ValueError("Elige un recorrido documentado completo o deja la guía pendiente.")
            if not movement_type(*selected):
                raise ValueError("El recorrido debe incluir un patio autorizado y ubicaciones distintas.")
        choices = guide_document_choices(group) if guided_confirmation else {}
        selections = {field: clean(field, shared[field]) for field in choices if field in shared}
        if guided_confirmation and any(value not in choices[field] for field, value in selections.items()):
            raise ValueError("Elige una de las lecturas de la guía o déjala pendiente.")
        if guided_confirmation and set(choices) - selections.keys():
            raise ValueError("Elige las alternativas de la guía o deja pendiente la revisión.")
        if "date" in selections:
            date_conflict_note = "El operador eligió una de las fechas documentales."
        if "dest" in selections:
            documentary_note = "El operador eligió uno de los destinos documentales."
        date_override = "date" in shared and any(
            clean("date", shared["date"]) != entry["data"].get("date") for entry in rows.values())
        if len(document_dates) > 1 and date_override and not date_conflict_note.strip():
            raise ValueError("Las páginas tienen fechas de emisión contradictorias. Indica el motivo documental de la fecha elegida antes de guardarla.")
        resolving_date = len(document_dates) > 1 and "date" in shared and bool(date_conflict_note.strip())
        date_targets = {rid for rid, entry in rows.items()
                        if entry["row"]["page_id"] == page_id and entry["row"]["status"] == "Pendiente"
                        and manual_emission_required(entry["data"])}
        confirming_date = bool(visible_header and date_targets and "date" in shared
                               and (len(document_dates) <= 1 or (guided_confirmation and resolving_date)))
        if visible_header and not guided_confirmation:
            evidence_fields = guide_evidence_fields(rows.values(), shared)
            if resolving_date:
                evidence_fields.discard("date")
            if (evidence_fields or other_source) and not documentary_note.strip():
                raise ValueError("Indica el motivo y la fuente que respalda el cambio del encabezado.")
        if confirming_date and not header_confirmed and approve:
            raise ValueError("Marca el cotejo del encabezado para confirmar la fecha de emisión, o guarda sin aprobar.")
        for rid, entry in rows.items():
            row = entry["row"]
            old = json.loads(row["data"])
            shared_edits = {k: v for k, v in shared.items() if clean(k, v) != entry["data"].get(k)}
            if confirming_date and rid not in date_targets and not resolving_date:
                shared_edits.pop("date", None)
            confirming_row = confirming_date and rid in date_targets and header_confirmed
            edits = shared_edits | materials.get(rid, {})
            checked = rid in confirmed
            material_edits = materials.get(rid, {})
            quantity_checked = checked or (guided_confirmation and "signed" in material_edits)
            unit_checked = checked or (guided_confirmation and "unit" in material_edits)
            structure_checked = checked or (guided_confirmation and "desc" in material_edits and
                (old.get("ocr_source") != "RapidOCR" or {"desc","signed","unit"} <= material_edits.keys()))
            if guided_confirmation and row["status"] != "Pendiente":
                continue
            header_checked = header_confirmed and row["status"] == "Pendiente"
            resolving_route = bool(visible_header and "dest" in shared and documentary_note.strip()
                                   and entry["data"].get("documentary_route_conflict"))
            category_checked = rid in residual_confirmed
            if not (edits or checked or header_checked or resolving_date or confirming_row or resolving_route
                    or category_checked or (pending_observation and route_edit and pending_route(old))):
                continue
            if row["status"] != "Pendiente":
                raise ValueError("Reabre los movimientos aprobados antes de cambiar los datos de esta guía.")
            data = _edit_data(old, edits, actor, quantity_confirmed=quantity_checked, unit_confirmed=unit_checked,
                              structure_confirmed=structure_checked, residual_confirmed=category_checked,
                              validate_existing_amount=False)
            if confirming_row:
                evidence = documentary_note.strip() or "Cotejo visual del recuadro Fecha de emisión en la página seleccionada."
                data = _confirmed_emission(data, old, lot, key, source_pages[page_id], actor, stamp, evidence)
            if resolving_route:
                data["route_conflict_resolution"] = {"origin": data.get("origin"), "dest": data.get("dest"),
                                                     "actor": actor, "reason": documentary_note.strip(), "at": stamp}
            if pending_observation and route_edit and old.get("route_observation"):
                source = source_pages[row["page_id"]]
                data["route_observation_resolution"] = _route_resolution(
                    data, actor, documentary_note.strip() or "Cotejo visual de la observación y el encabezado en la página.",
                    source["source"], source["number"])
            if resolving_date:
                data["date_conflict_resolution"] = {
                    "document_dates": sorted(document_dates), "chosen": clean("date", shared["date"]),
                    "reason": date_conflict_note.strip(), "actor": actor, "time": stamp}
            if "gd" in edits and valid_folio(data.get("gd")):
                _check_page_folio(notes[row["page_id"]], _folio(data))
            if header_checked and not header_confirmation_valid(data, lot, key) and not (
                blocking_alerts(data).keys() & SHARED_ALERTS
            ):
                data.update(header_confirmed_at=stamp, header_confirmed_by=actor,
                            header_confirmed_scope={"lot": lot, "guide": list(key)},
                            header_confirmed_snapshot=header_snapshot(data))
            if structure_checked:
                data.pop("material_review_pending", None)
            elif (not guided_confirmation and rid in materials and set(entry["alerts"]) - SHARED_ALERTS - {"duplicados"}
                  and (set(materials[rid]) != {"category"}
                       or set(entry["alerts"]) - SHARED_ALERTS - {"duplicados", "categoría"})):
                data["material_review_pending"] = True
            if data == old:
                continue
            changes = {field: {"original": old.get(field), "nuevo": data.get(field)}
                       for field in (*GUIDE_FIELDS, *MATERIAL_FIELDS)
                       if old.get(field) != data.get(field) or (field == "date" and confirming_row)}
            _write_record(db, row, old, data, actor, "corrección_guía_fila", "Pendiente",
                          guía=key, cambios=changes, justificación=documentary_note.strip() or None)
            changed.append(rid)
        if changed:
            _event(db, lot, "corrección_guía", actor,
                   after={"guía": key, "registros": changed, "campos_compartidos": shared,
                          "filas_cotejadas": list(confirmed), "encabezado_cotejado": header_confirmed,
                          "resolución_fecha": date_conflict_note.strip() or None, "solo_pendientes": pending_only})
        if not approve:
            return changed
        view = review_snapshot(db, lot, unit_catalog, guided_reopen=key if guided_confirmation else None)
        approved = []
        for rid in sorted(rows.keys() & view["ready"].keys()):
            entry = view["entries"][rid]
            row = entry["row"]
            _write_record(db, row, json.loads(row["data"]), entry["data"], actor, "aprobar_guía",
                          "Aprobado", stamp, actor, guía=key)
            approved.append(rid)
        if approved:
            _event(db, lot, "resumen_aprobación_guía", actor, after={"guía": key, "registros": approved})
        if guided_confirmation:
            source_page = source_pages.get(page_id)
            _event(db, lot, "decisión_guía_v053", actor,
                   source=source_page["source"] if source_page else None,
                   page=source_page["number"] if source_page else None,
                   before={"guía": key, "versiones": current, "alternativas": choices,
                           "lecturas": {rid: {field: entry["data"].get(field) for field in
                                        ("date_evidence", "route_evidence", "emission_place_raw", "emission_place_reread")}
                                        for rid, entry in rows.items()} if choices else {}},
                   after={"guía": key, "decisión": "Sí", "página_id": page_id, "selecciones": selections,
                          "movimientos_corregidos": changed, "movimientos_confirmados": approved,
                          "campos_compartidos": shared, "materiales_corregidos": materials})
        return {"changed": changed, "approved": approved}


def change(db, rid, version, actor, edits=None, action="guardar", duplicate_note="",
           *, quantity_confirmed=False, unit_confirmed=False, structure_confirmed=False,
           reopen_reason="", unit_catalog=None):
    if action not in {"guardar", "aprobar", "eliminar", "reabrir"}:
        raise ValueError("Acción desconocida")
    db.execute("BEGIN IMMEDIATE")
    with db:
        row = db.execute("SELECT r.*,p.lot,p.source,p.number,p.digest,p.note FROM records r "
                         "JOIN pages p ON p.id=r.page_id WHERE r.id=?", (rid,)).fetchone()
        if row is None or row["version"] != version or row["status"] == "Eliminado":
            raise ValueError("El registro cambió. Recarga antes de continuar.")
        old = json.loads(row["data"])
        if row["status"] == "Aprobado" and action != "reabrir":
            raise ValueError("Reabre el movimiento aprobado con un motivo antes de modificarlo.")
        if action == "reabrir":
            if row["status"] != "Aprobado" or not actor.strip() or not reopen_reason.strip() or edits:
                raise ValueError("Para reabrir se requiere un movimiento aprobado, usuario y motivo.")
        data = old
        if action in {"guardar", "aprobar"}:
            data = _edit_data(old, edits or {}, actor, quantity_confirmed=quantity_confirmed,
                              unit_confirmed=unit_confirmed, structure_confirmed=structure_confirmed)
            if edits and "date" in edits and data.get("date") != old.get("date"):
                view = review_snapshot(db, row["lot"], unit_catalog)
                group = next(group for group in view["groups"].values()
                             if any(e["row"]["id"] == rid for e in group["entries"]))
                if len(guide_document_dates(group)) > 1:
                    raise ValueError("Resuelve las fechas documentales contradictorias desde Datos de la guía, con un motivo documentado.")
            if edits and "gd" in edits and valid_folio(data.get("gd")):
                _check_page_folio(row["note"], _folio(data))
        status = "Pendiente"
        stamp = user = None
        duplicates = []
        if action == "aprobar":
            if data.get("excluded") or outside_scope(data.get("origin"), data.get("dest")):
                raise ValueError("Base Melinka queda fuera del proyecto.")
            required = ("date", "origin", "dest", "desc", "gd", "signed", "unit")
            missing = [HEADERS[KEYS.index(k)] if k in KEYS else "Unidad"
                       for k in required if not data.get(k)]
            if missing:
                raise ValueError("Completa: " + ", ".join(missing))
            if data["origin"].casefold() == data["dest"].casefold():
                raise ValueError("Origen y destino deben ser distintos")
            if assess_movement(data)["clase"] in NON_INVENTORY_CLASSES:
                raise ValueError("El movimiento se conserva sin efecto de inventario porque la guía no acredita participación de un patio.")
            if not actor.strip():
                raise ValueError("Indica el usuario que aprueba.")
            data.pop("requires_individual_review", None)
            data.pop("guide_reopen_context", None)
            alerts = blocking_alerts(data, incomplete=document_blocked(db, row), unit_catalog=unit_catalog)
            active, _, _ = _duplicate_context(db, row["lot"])
            candidates = {r["id"]: {"row": r, "data": data if r["id"] == rid else value}
                          for r, value in active}
            for group in attach_document_date_history(db, row["lot"], _guide_groups(candidates, ())).values():
                if candidates[rid] in group["entries"]:
                    alerts.update(_shared_conflicts(group))
                    break
            if alerts:
                if "cantidad" in alerts:
                    raise ValueError("Confirma la cantidad ambigua cotejándola con la guía.")
                raise ValueError(" · ".join(alerts.values()))
            duplicates = duplicate_matches(db, row, data)
            if _protected_match(duplicates):
                raise ValueError("Posibles duplicados de movimientos ya aprobados en este lote. "
                                 "Revisa el registro original antes de aprobar otra copia.")
            local_matches = [match for match in duplicates if match["Tipo"] == "Duplicado del lote"]
            if local_matches and not duplicate_note.strip():
                ids = [match["ID"] for match in local_matches]
                raise ValueError(f"Posibles duplicados {ids}. Indica el motivo para aprobar.")
            status, stamp, user = "Aprobado", now(), actor
        elif action == "eliminar":
            view = review_snapshot(db, row["lot"], unit_catalog)
            group = next((group for group in view["groups"].values()
                          if any(e["row"]["id"] == rid for e in group["entries"])), {})
            if len(guide_document_dates(group)) > 1 and not duplicate_note.strip():
                raise ValueError("Indica el motivo documental para excluir esta versión con fechas contradictorias.")
            status = "Eliminado"
        elif action == "reabrir":
            data = _reopened_data(old)
        elif action == "guardar" and data == old:
            return
        _write_record(db, row, old, data, actor, action, status, stamp, user,
                      justificación=(reopen_reason if action == "reabrir" else duplicate_note) or None,
                      posibles_duplicados=duplicates)


def reconcile_export(db, lot, unit_catalog=None):
    """Distinguish confirmed incorporation from files awaiting reconciliation."""
    entries = review_snapshot(db, lot, unit_catalog)["entries"]
    _, index, exported = _duplicate_context(db)
    eligible, blocked, notices = {}, [], []
    for rid, entry in entries.items():
        if entry["state"] != "Aprobado":
            continue
        row, data = entry["row"], entry["data"]
        matches = _review_matches(db, row, data, index)
        published = [match for match in matches if match["Tipo"] in ("Excel generado", "Incorporado")]
        fields = {"GD": data.get("gd"), "Material": data.get("desc"), "Fila": rid}
        if rid in exported or published:
            own = exported.get(rid, ())
            official = any(status == "Incorporado" for _, status, _ in own) or any(
                match["Tipo"] == "Incorporado" for match in published)
            detail = ("Incorporación a la planilla madre confirmada" if official else
                      "Archivo emitido. Incorporación a la planilla madre sin confirmar")
            blocked.append(fields | {"Motivo": detail,
                                     "Lotes": ", ".join(sorted({m["Lote"] for m in published})),
                                     "Evidencia": " · ".join(sorted({m["Evaluación"] for m in published})),
                                     "Histórico": True, "Incorporado": official,
                                     "Emisiones": sorted({emission for _, _, emission in own} |
                                                         {m["Emisión"] for m in published if m["Emisión"]})})
            continue
        prior = [m for m in matches if m["Tipo"] == "Aprobado" and m["Ámbito"] == "Otro lote"]
        if prior:
            notices.append(fields | {"Motivo": "Aprobado en otro lote. Coteja su incorporación antes de confirmar",
                                      "Lotes": ", ".join(sorted({m["Lote"] for m in prior}))})
        if not entry["can_export"]:
            blocked.append(fields | {"Motivo": " · ".join(entry["alerts"].values()), "Histórico": False})
            continue
        eligible[rid] = row["version"]
    return {"eligible": eligible, "blocked": blocked, "notices": notices}


def review_excel(entries):
    """Build a read-only snapshot of all current approvals, with no emission event."""
    approved = [entry for entry in entries if entry["state"] == "Aprobado"]
    invalid = [entry["row"]["id"] for entry in approved if not positive(entry["data"].get("signed"))]
    if invalid:
        raise ValueError("Corrige la cantidad en los aprobados #" + ", #".join(map(str, invalid)) +
                         " antes de descargar. El Excel requiere cantidades positivas.")
    return _build_excel((entry["data"] for entry in approved), purpose="revisión")


def export_xlsx(db, lot, unit_catalog=None, *, actor="Sistema", purpose="definitivo", expected=None):
    if not actor.strip():
        raise ValueError("Identifícate antes de preparar el Excel.")
    if purpose not in {"prueba", "definitivo"}:
        raise ValueError("Tipo de exportación desconocido.")
    sync_document_exceptions(db, lot)
    db.execute("BEGIN IMMEDIATE")
    with db:
        entries = review_snapshot(db, lot, unit_catalog)["entries"]
        if purpose == "definitivo":
            plan = reconcile_export(db, lot, unit_catalog)
            selected = [entries[rid] for rid in plan["eligible"]]
            if expected is not None and expected != plan:
                raise ValueError("Cambió la conciliación. Revisa la selección y vuelve a confirmar.")
        else:
            selected = [entry for entry in entries.values() if entry["can_export"]]
        if not selected:
            if any(entry["state"] == "Aprobado" for entry in entries.values()):
                raise ValueError("No hay aprobados disponibles para un Excel nuevo. Revisa las alertas y los Excel generados.")
            raise ValueError("El lote aún no tiene movimientos aprobados")
        payload = _build_excel((entry["data"] for entry in selected), purpose=purpose)
        ids = [entry["row"]["id"] for entry in selected]
        action = "generación_excel_prueba" if purpose == "prueba" else "generación_excel"
        details = {"registros": ids, "tipo": purpose,
                   "versions": {str(entry["row"]["id"]): entry["row"]["version"] for entry in selected},
                   "datos": {str(entry["row"]["id"]): entry["data"] for entry in selected}}
        if purpose == "definitivo":
            details["conciliación"] = {"excluidos": plan["blocked"], "avisos": plan["notices"]}
        eid = _event(db, lot, action, actor, after=details)
        db.execute("INSERT INTO excel_files(event_id,payload) VALUES(?,?)", (eid, payload))
        return payload, ids


def archived_exports(db, lot):
    states = export_states(db)
    rows = db.execute("SELECT a.id,a.lot,a.time,a.actor,json_array_length(a.after_json,'$.registros') AS rows, "
                      "CASE WHEN a.action='generación_excel_prueba' THEN 'prueba' ELSE 'definitivo' END AS purpose "
                      "FROM audit a JOIN excel_files f ON a.id=f.event_id WHERE a.lot=? ORDER BY a.id DESC",
                      (lot,)).fetchall()
    return [dict(row) | {"state": states.get(row["id"], "Incorporación sin confirmar")
                         if row["purpose"] == "definitivo" else "Archivo de prueba"} for row in rows]


def confirm_export_state(db, lot, event_id, actor, state, *, confirmed=False, expected=None):
    """Append a user's incorporation decision without changing the archived file."""
    if not actor.strip() or not confirmed or state not in {"Incorporado", "Sin incorporación"}:
        raise ValueError("Identifícate y confirma el estado de incorporación del archivo.")
    db.execute("BEGIN IMMEDIATE")
    with db:
        emission = db.execute("SELECT * FROM audit WHERE id=? AND lot=? AND action='generación_excel'",
                              (event_id, lot)).fetchone()
        if emission is None:
            raise ValueError("La emisión seleccionada no corresponde a este lote.")
        current = export_states(db).get(event_id, "Incorporación sin confirmar")
        if expected is not None and current != expected:
            raise ValueError("Cambió el estado de la emisión. Revisa la conciliación.")
        if current == state:
            return
        if current == "Incorporado":
            raise ValueError("Esta incorporación ya está confirmada y conserva su registro oficial.")
        emitted = [row for row in emission_rows(db) if row["emission"] == event_id]
        manifest = json.loads(emission["after_json"])["registros"]
        if not emitted or len(emitted) != len(manifest):
            raise ValueError("No se pudieron verificar todos los movimientos de la emisión.")
        if state == "Incorporado":
            _, index, previous = _duplicate_context(db)
            for row in emitted:
                data = json.loads(row["emitted_data"] or row["data"])
                own = any(status == "Incorporado" for _, status, _ in previous.get(row["id"], ()))
                matches = _review_matches(db, row, data, index)
                if own or any(match["Tipo"] == "Incorporado" for match in matches):
                    raise ValueError("El archivo coincide con movimientos cuya incorporación ya está confirmada.")
                if not positive(data.get("signed")):
                    raise ValueError("La emisión contiene cantidades que requieren corrección antes de incorporar.")
        action = "incorporación_confirmada" if state == "Incorporado" else "emisión_no_incorporada"
        _event(db, lot, action, actor, before={"estado": current},
               after={"emisión": event_id, "estado": state, "registros": manifest})


def archived_excel(db, lot, event_id):
    return db.execute("SELECT f.payload FROM excel_files f JOIN audit a ON a.id=f.event_id "
                      "WHERE a.lot=? AND a.id=?", (lot, event_id)).fetchone()[0]


def _build_excel(rows, *, purpose):
    book = Workbook()
    sheet = book.active
    sheet.title = {"prueba": "PRUEBA - NO INCORPORAR", "revisión": "Movimientos del lote",
                   "definitivo": "Movimientos"}[purpose]
    sheet.append(HEADERS)
    for cell in sheet[1]:
        cell.font = Font(color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="313F4B")
    for data in rows:
        values = [data.get(k) for k in KEYS]
        if values[0]:
            try:
                values[0] = date.fromisoformat(values[0])
            except (ValueError, TypeError):
                if purpose != "revisión":
                    raise
        sheet.append(values)
        for cell in sheet[sheet.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
        sheet.cell(sheet.max_row, 1).number_format = "dd/mm/yyyy"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for cell, width in zip(sheet[1], (14, 28, 28, 17, 45, 14, 14, 24, 21, 40, 15, 15)):
        sheet.column_dimensions[cell.column_letter].width = width
    output = BytesIO()
    try:
        book.save(output)
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        failure(logging.ERROR, "excel.serializacion", exc)
        raise
    return output.getvalue()

