"""Immutable, session-bound Excel downloads over the Streamlit service."""
from contextlib import closing
import json
from dataclasses import dataclass
import hashlib
from pathlib import Path
from time import monotonic

from inventory_routes import OUTSIDE_INVENTORY
import store

EXPIRES_AFTER = 600


@dataclass(frozen=True)
class ExcelDownload:
    database: Path
    lot: str
    actor: str
    filename: str
    payload: bytes
    records: tuple
    partial: bool
    excluded: int
    event: int
    sha256: str
    expires: float
    emission: int | None = None

    def expired(self):
        return monotonic() >= self.expires

    def details(self):
        return _details(self.records, self.partial, self.excluded, self.sha256, self.emission)

    def deliver(self):
        # The UI calls this with the closed workbook held by the current Streamlit session.
        if self.expired():
            raise ValueError("El Excel venció. Actualiza el archivo antes de descargar.")
        action = "descarga_excel_archivado" if self.emission else "descarga_excel_revision"
        with closing(store.connect_existing(self.database)) as db:
            store.event(db, self.lot, action, self.actor,
                        after=self.details() | {"preparacion": self.event, "estado": "Solicitado a la aplicación"})
        return self.payload


def _details(records, partial, excluded, sha256, emission):
    return {"registros": [{"id": rid, "version": version} for rid, version in records],
            "sha256": sha256, "parcial": partial, "excluidos_por_cantidad": excluded, "emision": emission}


def _prepare(db, lot, actor, filename, payload, records, partial=False, excluded=0, emission=None):
    database = next(row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main")
    if not database or not actor.strip():
        raise ValueError("Indica tu Nombre y Patio para descargar desde una base local.")
    checksum = hashlib.sha256(payload).hexdigest()
    action = "preparacion_excel_archivado" if emission else "preparacion_excel_revision"
    with db:
        event_id = store._event(db, lot, action, actor, after=_details(records, partial, excluded, checksum, emission))
    return ExcelDownload(Path(database), lot, actor, filename, payload, records, partial,
                         excluded, event_id, checksum, monotonic() + EXPIRES_AFTER, emission)


def partial_review(db, lot, view):
    if view["open_documents"] or any(entry["state"] not in ("Aprobado", OUTSIDE_INVENTORY)
                                    for entry in view["entries"].values()):
        return True
    status = db.execute("SELECT status FROM lots WHERE id=?", (lot,)).fetchone()[0]
    return status in ("En proceso", "Interrumpido") or any(
        page["Estado"] == "Sin movimientos · revisar página" for page in store.page_coverage(db, lot, view)
    )


def prepare_review(db, lot, actor):
    # Materialize the approval set inside one consistent read transaction. Workbook creation
    # and delivery happen afterward, without holding a lock on the database.
    with db:
        db.execute("BEGIN")
        view = store.review_snapshot(db, lot)
        approved = [entry for entry in view["entries"].values() if entry["state"] == "Aprobado"]
        valid = [entry for entry in approved if store.positive(entry["data"].get("signed"))]
        excluded = len(approved) - len(valid)
        if not valid:
            raise ValueError("Este lote no tiene movimientos aprobados con cantidad válida para descargar.")
        partial = bool(excluded) or partial_review(db, lot, view)
    records = tuple((entry["row"]["id"], entry["row"]["version"]) for entry in valid)
    prefix = "Revision_parcial_" if partial else "Revision_"
    return _prepare(db, lot, actor, prefix + lot[:8] + ".xlsx", store.review_excel(valid), records, partial, excluded)


def prepare_archived(db, lot, emission, actor):
    row = db.execute("SELECT after_json FROM audit WHERE id=? AND lot=? "
                     "AND action IN ('generación_excel','generación_excel_prueba')", (emission, lot)).fetchone()
    if row is None:
        raise ValueError("El archivo no corresponde al lote.")
    metadata = json.loads(row[0])
    versions = metadata.get("versions", {})
    records = tuple((rid, versions.get(str(rid))) for rid in metadata["registros"])
    payload = store.archived_excel(db, lot, emission)
    if payload is None:
        raise ValueError("No se encontró el Excel archivado.")
    return _prepare(db, lot, actor, f"Archivo_emitido_{emission}.xlsx", payload, records, emission=emission)
