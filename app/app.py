"""Streamlit entry point for the local reviewer."""
import json
import logging
import os
import sqlite3
from contextlib import closing
from decimal import Decimal
from datetime import date, datetime, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from local_data import configured_database
from technical_log import failure
from document_viewer import document_viewer
from guide_search import connect_search
from guide_search_ui import SEARCH_TAB, search_panel
from inventory_routes import LABELS, OUTSIDE_INVENTORY
from catalog import material_key, read_catalog
from center_catalog import active_catalog
from material_categories import category_options, validate_active_catalog
from perfil import MODE
from review_confirmation import (header_confirmation_valid, header_review_context, header_widget_key,
                                 manual_date_valid, manual_emission_required)
from service import process_uploads
from review_policy import DOCUMENT, READY, REVIEW, quantity_issue
from rules import movement_type
from store import (HEADERS, KEYS, SHARED_ALERTS, add_record, approve_batch, archived_excel,
                   archived_exports, change, confirm_export_state, connect_existing, correct_guide, export_xlsx, guide_page,
                   DatabaseStartupError, DuplicateUpload,
                   guide_needs_review, reconcile_export, resolve_document, review_excel, review_snapshot,
                   sync_document_exceptions, documentary_coverage, page_coverage, guide_document_dates, guide_evidence_fields)

from operator_actions import (checked_correct_guide as correct_guide, checked_change as change,
    checked_resolve_document as resolve_document)
from operator_ui import proposal_panel, duplicate_panel, alert_center, review_download, archived_download
from work_session import ALL_LOTS, NO_PATIO, PATIO_LABELS, DeclaredName, lots_for_patio
from store import event
from simple_review import requires_decision, review_guides

st.set_page_config(page_title="Guías de patios", layout="wide")
st.markdown(
    '<style>h1,h2,h3{color:#313F4B} [data-testid="stCaptionContainer"]{color:#7F7F7F}'
    '[data-testid="stMetricValue"]{color:#5E8E89}</style>', unsafe_allow_html=True
)
st.title("AquaChile · Guías de Patios")
st.caption("v1.0 · Candidata local")
try:
    validate_active_catalog()
except (ValueError, OSError):
    st.error("No se pudo validar el catálogo de categorías. Revisa el perfil configurado.")
    st.stop()
if MODE == "ensayo":
    st.warning("Modo ensayo · catálogo de ejemplo para documentos ficticios.")
else:
    st.caption("Perfil operacional · catálogo autorizado.")

name = st.sidebar.text_input("Nombre", key="nombre", max_chars=100).strip()
patio = st.sidebar.selectbox("Patio", tuple(PATIO_LABELS), index=None, key="patio", placeholder="Selecciona un patio")
actor = DeclaredName(name, patio) if name and patio else ""
st.sidebar.caption("Identificación declarada para la auditoría.")
if actor:
    st.sidebar.text(f"{actor} · {patio}")
try:
    database = configured_database()
    data_dir = database.parent
except (ValueError, OSError) as exc:
    st.error(f"No se pudo iniciar Guías de Patios. {exc}")
    st.stop()
try:
    active_catalog()
except (ValueError, OSError) as exc:
    st.warning(f"Catálogo de centros desactivado. {exc}")
catalog_error = False
try:
    catalog = read_catalog(data_dir / "catalogo.csv")
except (ValueError, OSError) as exc:
    catalog = {}
    catalog_error = True
    st.warning(f"No se pudo leer el catálogo local: {exc}")


def display_date(value):
    try:
        return date.fromisoformat(value).strftime("%d-%m-%Y")
    except (ValueError, TypeError):
        return value or ""


def display_timestamp(value):
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc).strftime("%d-%m-%Y %H:%M:%S UTC")
    except (ValueError, TypeError):
        return value or ""


def display_record(data):
    return {label: display_date(data.get(field)) if field == "date" else data.get(field)
            for label, field in zip(HEADERS, KEYS)}


def category_column():
    return st.column_config.SelectboxColumn(
        "Categoría", options=category_options(), width="medium", required=True,
        help="Elige la familia del material. Si no puedes identificarla, conserva Por clasificar y guarda sin aprobar.")


def edit_material(db, entry):
    row, data = entry["row"], entry["data"]
    rid = row["id"]
    st.caption(f'{entry["state"]} · {entry["confidence"]}')
    if entry["alerts"]:
        for message in entry["alerts"].values():
            st.warning(message)
    if data.get("qty") or data.get("unit_raw"):
        st.caption(f'Lectura original · cantidad {data.get("qty") or "—"} · unidad {data.get("unit_raw") or "—"}')
    if data.get("qty_crop") or data.get("unit_crop"):
        st.caption(f'Segunda lectura OCR · cantidad {data.get("qty_crop") or "—"} · unidad {data.get("unit_crop") or "—"}')
    if data.get("origin_raw") or data.get("dest_raw") or data.get("shipping_dest_raw"):
        st.caption(f'Documento · origen {data.get("origin_raw") or "—"} · destino {data.get("dest_raw") or "—"}'
                   f' · punto de destino {data.get("shipping_dest_raw") or "—"}')
    movement = None if data.get("excluded") else movement_type(
        data.get("origin"), data.get("dest"), data.get("recycling_provider")
    )
    st.caption(f'Tipo según ubicaciones · {movement or "Patio por confirmar"}'
               f' · Unidad {data.get("unit_source") or "por verificar"}')
    if data.get("operational_confirmation"):
        st.caption(f'Regla aplicada en la propuesta · {data["operational_confirmation"]}')
    duplicates = entry["duplicates"]
    if duplicates:
        st.dataframe(duplicates, hide_index=True, width="stretch")
    if row["approved_at"]:
        st.caption(f'Aprobado por {row["approved_by"]} · {display_timestamp(row["approved_at"])}')
    if row["status"] == "Aprobado":
        st.dataframe([display_record(data)], hide_index=True)
        with st.form(f'reopen-{rid}-{row["version"]}'):
            reason = st.text_input("Motivo para reabrir el movimiento aprobado")
            reopen = st.form_submit_button("Reabrir para corregir", disabled=not actor)
        if reopen:
            try:
                change(db, rid, row["version"], actor, action="reabrir", reopen_reason=reason)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
        return
    catalog_unit = catalog.get(material_key(data.get("desc")))
    if catalog_unit:
        st.caption(f"Unidad del catálogo al aprobar: {catalog_unit}")
    with st.form(f'edit-{rid}-{row["version"]}'):
        st.caption("Usa fecha de emisión DD-MM-AAAA y cantidad positiva.")
        columns = (*HEADERS, "Unidad")
        values = {h: str(data.get(k)) if data.get(k) is not None else ""
                  for h, k in zip(columns, (*KEYS, "unit"))}
        values["Fecha"] = display_date(data.get("date"))
        if type(data.get("signed")) in (int, float):
            values["Cantidad"] = format(Decimal(str(data["signed"])), "f").replace(".", ",")
        edited = st.data_editor(pd.DataFrame([values]), hide_index=True, width="stretch",
                                column_config={**{h: st.column_config.TextColumn(h) for h in columns},
                                                "Categoría": category_column(),
                                               "Fecha": st.column_config.TextColumn("Fecha de emisión (DD-MM-AAAA)")})
        reason = st.text_input("Evidencia documental para una contradicción, exclusión o duplicado")
        verified = st.checkbox("Cotejé la guía y confirmé el patio, material, unidad y cantidad")
        unit_confirmed = st.checkbox("Confirmé una unidad documental que difiere de la regla de la familia")
        quantity_confirmed = bool(quantity_issue(data)) and st.checkbox(
            "Verifiqué en el escaneo la cantidad ingresada para esta lectura ambigua"
        )
        delete_confirmed = st.checkbox("Confirmo eliminar esta fila")
        buttons = st.columns(3)
        save = buttons[0].form_submit_button("Guardar", disabled=not actor)
        approve = buttons[1].form_submit_button("Aprobar", type="primary", disabled=not actor or catalog_error)
        delete = buttons[2].form_submit_button("Eliminar", disabled=not actor)
    if save or approve or delete:
        try:
            if approve and not verified:
                raise ValueError("Confirma el cotejo de la guía antes de aprobar.")
            if delete and not delete_confirmed:
                raise ValueError("Confirma la eliminación de la fila.")
            edits = dict(zip((*KEYS, "unit"), edited.iloc[0].tolist()))
            action = "eliminar" if delete else "aprobar" if approve else "guardar"
            change(db, rid, row["version"], actor, None if delete else edits, action, reason,
                   quantity_confirmed=quantity_confirmed, unit_confirmed=unit_confirmed,
                   structure_confirmed=verified, unit_catalog=catalog)
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
        except sqlite3.Error as exc:
            failure(logging.ERROR, "sqlite.guardar", exc)
            st.error("No se guardó la operación. Recarga el lote y vuelve a intentarlo.")


def document_panel(db, lot, item):
    st.warning("Requiere documento adicional · " + DOCUMENT)
    if item["resolved_at"]:
        st.caption(f'Cierre administrativo por {item["resolved_by"]} · {item["resolution"]}. '
                   "El cierre no recupera materiales. Para extraerlos se necesita una copia legible.")
        return
    st.caption("Solicita una copia legible. Si la incidencia ya se atendió, registra el motivo de resolución.")
    with st.expander("Cierre administrativo · no recupera materiales"):
        with st.form(f'doc-{item["id"]}'):
            disposition = st.selectbox("Estado documental al cerrar",
                                       ["Revisada sin movimientos recuperados", "Excluida con motivo"])
            reason = st.text_input("Motivo de resolución")
            resolve = st.form_submit_button("Registrar cierre administrativo", disabled=not actor)
    if resolve:
        try:
            resolve_document(db, lot, item["id"], actor, reason, disposition=disposition)
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))


def request_approval(lot, ready, reviewer):
    st.session_state[f"batch-plan-{lot}"] = (ready, reviewer)


def batch_controls(db, lot, snapshot):
    ready = snapshot["ready"]
    if snapshot["open_documents"]:
        st.warning("La aprobación de filas listas deja las incidencias documentales pendientes.")
    if ready:
        with st.expander(f"Ver {len(ready)} movimientos listos"):
            st.dataframe([
                display_record(snapshot["entries"][rid]["data"]) | {"Unidad": snapshot["entries"][rid]["data"].get("unit")}
                for rid in ready
            ], column_order=("GD", "Fecha", "Origen", "Destino", "Material", "Cantidad", "Unidad"),
                hide_index=True, width="stretch")
    label = "Aprobar 1 movimiento listo" if len(ready) == 1 else f"Aprobar {len(ready)} movimientos listos"
    st.button(label, type="primary",
              disabled=not (ready and actor) or catalog_error,
              on_click=request_approval, args=(lot, ready, actor))
    if request := st.session_state.pop(f"batch-plan-{lot}", None):
        expected, reviewer = request
        try:
            if catalog_error or reviewer != actor:
                raise ValueError("Verifica el usuario y el catálogo antes de aprobar.")
            ids = approve_batch(db, lot, expected, actor, confirmed=True, unit_catalog=catalog)
            st.session_state[f"batch-result-{lot}"] = len(ids)
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
        except sqlite3.Error as exc:
            failure(logging.ERROR, "sqlite.aprobar", exc)
            st.error("La aprobación se revirtió. No se aprobó ningún movimiento.")
    if (result := st.session_state.pop(f"batch-result-{lot}", None)) is not None:
        st.success(f"Se aprobaron {result} movimientos. El Excel está en Resumen y Excel.")


GUIDE_INPUTS = {"date": "Fecha de emisión (DD-MM-AAAA)", "origin": "Origen", "dest": "Destino",
                "carrier": "Transportista"}
MATERIAL_INPUTS = {"gd": "GD", "desc": "Material", "signed": "Cantidad", "unit": "Unidad",
                   "category": "Categoría"}


def individual_alerts(entry):
    return {key: text for key, text in entry["alerts"].items()
            if key not in SHARED_ALERTS and key != "duplicados" and text != DOCUMENT}


def guide_order(key, group):
    locations = [(entry["row"]["source"], entry["row"]["number"]) for entry in group["entries"]]
    locations.extend((item["source"], item["number"]) for item in group["documents"])
    return min((source.casefold(), number or 0, key) for source, number in locations)


def guide_name(key, group):
    if key[0] == "gd":
        issuer = f" · emisor {key[2]}" if len(key) > 2 else ""
        return f"GD {key[1]}{issuer}"
    source = group["documents"][0] if group["documents"] else group["entries"][0]["row"]
    return f'{source["source"]} · página {source["number"]}' if source["number"] else source["source"]


def guide_status(group):
    if group["documents"]:
        return "Documento incompleto"
    approved = sum(entry["state"] == "Aprobado" for entry in group["entries"])
    if approved == len(group["entries"]):
        return "Completada"
    return "Parcialmente aprobada" if approved else "Pendiente de revisión"


def guide_form(db, lot, key, group, show_all, page_id):
    pending = [entry for entry in group["entries"] if entry["row"]["status"] == "Pendiente"]
    if not pending:
        return
    shared_alerts = sorted({text for entry in pending for k, text in entry["alerts"].items()
                            if k in SHARED_ALERTS})
    exceptions = [entry for entry in pending
                  if entry["row"]["page_id"] == page_id and individual_alerts(entry)]
    page_pending = [entry for entry in pending if entry["row"]["page_id"] == page_id]
    show_materials = show_all
    if not show_all and len(page_pending) > len(exceptions):
        show_materials = st.checkbox("Editar también materiales sin alertas",
                                     key=f"all-materials-{lot}-{key}-{page_id}")
    editable = page_pending if show_materials else exceptions
    other_pages = sum(entry["row"]["page_id"] != page_id and bool(individual_alerts(entry)) for entry in pending)
    if other_pages:
        st.caption(f"Hay {other_pages} materiales con alertas en otras páginas de esta guía.")
    versions = {entry["row"]["id"]: entry["row"]["version"] for entry in group["entries"]}
    stamp = f"{page_id}-{hash(tuple(versions.items()))}"
    for alert in shared_alerts:
        st.warning(alert)
    draft_key = (lot, key, page_id)
    drafts = st.session_state.setdefault("material-drafts", {})
    inputs = st.session_state.setdefault("material-editor-inputs", {})
    page_versions = {entry["row"]["id"]: entry["row"]["version"] for entry in page_pending}
    if draft_key in drafts and drafts[draft_key]["versions"] != page_versions:
        drafts.pop(draft_key)
        inputs.pop(draft_key, None)
        st.info("Los movimientos cambiaron desde el borrador. Se muestran los valores guardados; revisa la categoría.")
    with st.container(key=f"guide-{lot}-{key}-{stamp}"):
        shared = {}
        date_conflict_note = ""
        if len(guide_document_dates(group)) > 1:
            st.dataframe([{"Archivo": item["source"], "Página": item["page"],
                           "Fecha de emisión documental": display_date(item["date"]), "Estado de fila": item["status"]}
                          for item in group.get("document_date_history", ())], hide_index=True)
            date_conflict_note = st.text_input("Motivo documental para resolver las fechas contradictorias",
                                               key=f"date-resolution-{lot}-{key}-{stamp}")
            st.caption("Elegir una fecha requiere identificar la versión válida o justificar otra fecha. No resuelve los posibles duplicados.")

        manual_date = any(e["row"]["page_id"] == page_id and manual_emission_required(e["data"]) for e in pending)
        edit_header = bool(shared_alerts or show_all)
        if edit_header:
            st.markdown("**Datos de la guía**")
            if manual_date:
                st.caption("Escribe la fecha del recuadro de emisión y marca el cotejo del encabezado. Se registrará con esta página.")
            else:
                st.caption("Coteja los datos con la página antes de aprobar. El patio se determina por origen y destino.")
            fields = st.columns(2)
            header_drafts = st.session_state.setdefault("shared-drafts", {})
            header_draft_key = (lot, key, stamp)
            header_draft = header_drafts.setdefault(header_draft_key, {})
            for index, (field, label) in enumerate(GUIDE_INPUTS.items()):
                values = {entry["data"].get(field) for entry in group["entries"]}
                default = (next(iter(values)) or "") if len(values) == 1 else ""
                if field == "date":
                    default = "" if manual_date and not guide_document_dates(group) else display_date(default)
                default = header_draft.get(field, default)
                value = fields[index % 2].text_input(label, value=default, key=f"shared-{lot}-{key}-{stamp}-{field}")
                header_draft[field] = value
                if value.strip():
                    shared[field] = value.strip()
        discrepancies = guide_evidence_fields(pending, shared)
        if len(guide_document_dates(group)) > 1:
            discrepancies.discard("date")
        other_source, documentary_note = False, ""
        if discrepancies:
            labels = ", ".join(GUIDE_INPUTS[field] for field in GUIDE_INPUTS if field in discrepancies)
            st.warning(f"El cambio difiere de la lectura documental en {labels}. Indica la fuente cotejada.")
            documentary_note = st.text_input("Motivo y fuente documental del cambio",
                                             key=f"source-note-{lot}-{key}-{stamp}")
        elif edit_header:
            with st.expander("Otra fuente documental"):
                other_source = st.checkbox("El dato se respalda con otra fuente", key=f"other-source-{lot}-{key}-{stamp}")
                if other_source:
                    documentary_note = st.text_input("Motivo y fuente documental del cambio",
                                                     key=f"source-note-{lot}-{key}-{stamp}")
        header_confirmed = False
        rescue_header = any(entry["data"].get("ocr_source") == "RapidOCR" for entry in pending)
        if not manual_date and all(header_confirmation_valid(entry["data"], lot, key) for entry in pending):
            st.caption("Encabezado cotejado. Revisa los campos pendientes indicados en esta guía.")
        elif edit_header or rescue_header:
            effective_header = [{field: shared.get(field, entry["data"].get(field)) for field in GUIDE_INPUTS}
                                for entry in pending]
            header_confirmed = st.checkbox("Cotejé fecha, origen, destino y transportista de esta guía",
                                           key=header_widget_key(lot, key, versions,
                                                                 {"page_id": page_id, "fields": effective_header}))
        if editable and (edit_header or rescue_header):
            st.caption("El cotejo del encabezado se aplica a los campos compartidos.")
        base = {}
        materials = []
        if editable:
            title = ("Materiales de esta página" if any(not individual_alerts(entry) for entry in editable)
                     else "Materiales con alertas propias")
            st.markdown(f"**{title} ({len(editable)})**")
            st.caption("En Categoría, abre el desplegable y elige la familia. Si falta evidencia, conserva Por clasificar y guarda sin aprobar. "
                       "Marca Cotejado solo después de verificar las lecturas de la fila.")
            for entry in page_pending:
                row, data = entry["row"], entry["data"]
                values = {label: str(data.get(field) if data.get(field) is not None else "")
                          for field, label in MATERIAL_INPUTS.items()}
                if type(data.get("signed")) in (int, float):
                    values["Cantidad"] = format(Decimal(str(data["signed"])), "f").replace(".", ",")
                base[row["id"]] = values
                if entry not in editable:
                    continue
                readings = " → ".join(str(data[k]) for k in ("qty", "qty_crop") if data.get(k))
                materials.append({"Fila": row["id"], "Archivo": row["source"], "Página": row["number"], **values,
                                  "Lectura OCR": readings, "Alerta": " · ".join(individual_alerts(entry).values()),
                                  "Cotejado": False})
            editor_key = f"material-exceptions-{lot}-{key}-{stamp}-{int(show_materials)}"
            if editor_key not in st.session_state or inputs.get(draft_key, {}).get("key") != editor_key:
                saved = drafts.get(draft_key, {}).get("rows", {})
                inputs[draft_key] = {"key": editor_key,
                                     "rows": [item | saved.get(item["Fila"], {}) for item in materials]}
            edited = st.data_editor(pd.DataFrame(inputs[draft_key]["rows"]), hide_index=True, width="stretch",
                                    key=editor_key,
                                    disabled=["Fila", "Archivo", "Página", "Lectura OCR", "Alerta"],
                                    column_order=["Categoría", "Material", "Cotejado", "Cantidad", "Unidad",
                                                  "Alerta", "Lectura OCR", "GD"],
                                    column_config={
                                        **{label: st.column_config.TextColumn(label)
                                           for label in MATERIAL_INPUTS.values()},
                                        "Fila": None, "Archivo": None, "Página": None,
                                        "Cotejado": st.column_config.CheckboxColumn("Cotejado", width="small"),
                                        "Cantidad": st.column_config.TextColumn("Cantidad", width="small"),
                                        "Unidad": st.column_config.TextColumn("Unidad", width="small"),
                                        "Categoría": category_column(),
                                    })
            saved = drafts.get(draft_key, {}).get("rows", {})
            drafts[draft_key] = {"versions": page_versions,
                                 "rows": saved | {item["Fila"]: item for item in edited.to_dict("records")}}
        approve = st.button("Aprobar y seguir",
                            key=f"approve-guide-{lot}-{key}-{stamp}",
                            disabled=not actor or catalog_error, type="primary")
        save = st.button("Guardar y seguir", key=f"save-guide-{lot}-{key}-{stamp}", disabled=not actor)
        defer = st.button("Dejar pendiente", key=f"defer-guide-{lot}-{key}-{stamp}", disabled=not actor)
        with st.expander("Otras acciones de guardado"):
            stay = st.button("Guardar sin aprobar", key=f"stay-guide-{lot}-{key}-{stamp}", disabled=not actor)
    if defer:
        event(db, lot, "dejar_pendiente_v05", actor, after={"guide": key, "page_id": page_id, "records": versions, "effect": "Sin guardar ni aprobar; se conserva el borrador de la sesión"})
        st.session_state[f"skip-guide-{lot}"] = (key, guide_order(key, group))
        st.rerun()
    if approve or save or stay:
        changes = {}
        confirmed = []
        if materials:
            for rid, item in drafts[draft_key]["rows"].items():
                if rid not in base:
                    continue
                rid = item["Fila"]
                edits = {field: item[label] for field, label in MATERIAL_INPUTS.items()
                         if item[label] != base[rid][label]}
                if edits:
                    changes[rid] = edits
                if item["Cotejado"]:
                    confirmed.append(rid)
        try:
            if (st.session_state.get(f"guide-focus-{lot}") != key or
                    st.session_state.get(f"grouped-page-{lot}-{key}") != page_id):
                raise ValueError("Cambió la selección de guía o página. Espera a que se actualice y vuelve a guardar.")
            result = correct_guide(db, lot, key, versions, actor, shared, changes, confirmed,
                                   approve=approve, header_confirmed=header_confirmed, page_id=page_id,
                                   unit_catalog=catalog, date_conflict_note=date_conflict_note,
                                   header_context=header_review_context(lot, key, versions) | {"page_id": page_id},
                                   visible_header=True, documentary_note=documentary_note,
                                   other_source=other_source)
            drafts.pop(draft_key, None)
            inputs.pop(draft_key, None)
            if not approve:
                result = {"changed": result, "approved": []}
            if result["approved"]:
                st.session_state.pop(f"final-plan-{lot}", None)
            st.session_state[f"guide-result-{lot}"] = (key, guide_order(key, group), set(versions), approve, result)
            if save:
                st.session_state[f"skip-guide-{lot}"] = (key, guide_order(key, group))
            st.rerun()
        except ValueError as exc:
            st.error(str(exc))
        except sqlite3.Error as exc:
            failure(logging.ERROR, "sqlite.corregir", exc)
            st.error("La corrección se revirtió. Vuelve a abrir la guía e inténtalo nuevamente.")


def next_pending(groups, queue, after):
    return next((key for key in queue if guide_order(key, groups[key]) > after), queue[0] if queue else None)


def guide_feedback(snapshot, queue, feedback):
    """Use the committed snapshot to decide whether to continue or stay."""
    previous, order, ids, approve, result = feedback
    groups = snapshot["groups"]
    related = [key for key, group in groups.items() if key == previous or
               any(entry["row"]["id"] in ids for entry in group["entries"])]
    current = next((key for key in related if key in queue), related[0] if related else None)
    entries = [entry for rid, entry in snapshot["entries"].items() if rid in ids]
    approved = sum(entry["state"] == "Aprobado" for entry in entries)
    remaining = len(entries) - approved
    new_approvals = any(snapshot["entries"][rid]["state"] == "Aprobado"
                        for rid in result["approved"] if rid in snapshot["entries"])
    if approve and new_approvals and not remaining and not any(key in queue for key in related):
        following = next_pending(groups, queue, order)
        name = guide_name(current, groups[current])
        if any(groups[key]["documents"] for key in related):
            message = f"{name} con sus movimientos aprobados. La guía sigue marcada como incompleta."
        else:
            message = f"{name} completada."
        if following is not None:
            message += f" Continúa con {guide_name(following, groups[following])}."
        st.success(message)
        return following or current, False
    if new_approvals and remaining:
        outstanding = "Falta 1." if remaining == 1 else f"Faltan {remaining}."
        st.success(f"Se aprobaron {approved} de {len(entries)} movimientos. {outstanding}")
    elif new_approvals:
        st.success(f"Se aprobaron {approved} movimientos. Queda una incidencia documental.")
    elif result["changed"]:
        st.success(f'Se guardaron los datos de {len(result["changed"])} movimientos.')
    else:
        st.info("Se conservaron los valores y cotejos registrados.")
    pending = [{"Material": entry["data"].get("desc") or f'Fila #{entry["row"]["id"]}',
                "Archivo": entry["row"]["source"], "Página": entry["row"]["number"],
                "Qué falta": " · ".join(f"{field.capitalize()}. {reason}"
                                        for field, reason in entry["alerts"].items())}
               for entry in entries if entry["state"] == REVIEW]
    if pending:
        st.write("Completa estos datos y vuelve a guardar y aprobar.")
        st.dataframe(pending, hide_index=True, width="stretch")
    if any(entry["state"] == READY for entry in entries):
        st.info("Hay movimientos listos. Pulsa Guardar y aprobar o usa la aprobación del lote.")
    return current, not approve


def select_review_guide(widget_key, focus_key, held_key):
    st.session_state[focus_key] = st.session_state[widget_key]
    st.session_state.pop(held_key, None)


def open_summary():
    st.session_state["requested-tab"] = "Descargar Excel"


def review(db, lot, snapshot):
    st.subheader("Revisar pendientes")
    mode = st.radio("Revisar por", ["Guía", "Categoría", "Fecha", "Ubicación", "Cantidad/unidad", "Duplicados"], horizontal=True, key=f"review-mode-{lot}")
    if mode != "Guía":
        alert_center(db, lot, snapshot, actor, mode, category_column)
        return
    groups = snapshot["groups"]
    ordered = sorted(groups, key=lambda key: guide_order(key, groups[key]))
    queue = [key for key in ordered if guide_needs_review(groups[key])]
    focus_key, held_key = f"guide-focus-{lot}", f"guide-held-{lot}"
    selected = st.session_state.get(focus_key)
    if feedback := st.session_state.pop(f"guide-result-{lot}", None):
        selected, hold = guide_feedback(snapshot, queue, feedback)
        st.session_state[held_key] = selected if hold else None
    if skipped := st.session_state.pop(f"skip-guide-{lot}", None):
        previous, order = skipped
        following = next((k for k in queue if guide_order(k, groups[k]) > order), None)
        if following is None:
            st.info(f"Recorrido terminado. Quedan {len(queue)} guías con intervención; ninguna se aprobó por dejarlas pendientes.")
            st.session_state[f"round-ended-{lot}"] = True
        else:
            selected = following
            st.session_state[held_key] = None
            st.success(f"Continúa con {guide_name(following, groups[following])}. Los pendientes anteriores se conservan.")
    for column, (label, count) in zip(st.columns(3), (
        ("Guías que necesitan intervención", snapshot["interventions"]),
        ("Materiales con cantidades dudosas", snapshot["quantity_count"]),
        ("Listos para aprobar", len(snapshot["ready"])),
    )):
        column.metric(label, count)
    batch_controls(db, lot, snapshot)
    show_all = st.checkbox("Mostrar todas las guías", key=f"show-all-guides-{lot}")
    if not queue:
        st.success("Revisión finalizada")
        if snapshot["ready"]:
            st.info("Puedes aprobar los movimientos listos para incluirlos en el Excel listo para descargar.")
        st.button("Ir al resumen y descargar Excel", on_click=open_summary)
    options = ordered if show_all else queue
    if (not show_all and selected in groups and selected == st.session_state.get(held_key)
            and selected not in queue and any(entry["state"] == READY for entry in groups[selected]["entries"])):
        options = [key for key in ordered if key in queue or key == selected]
    if not options:
        st.session_state.pop(focus_key, None)
        return

    def label(key):
        group = groups[key]
        return f'{guide_name(key, group)} · {guide_status(group)} · {len(group["entries"])} materiales'

    if selected not in options:
        selected = next_pending(groups, queue, guide_order(selected, groups[selected])) if selected in groups else None
        selected = selected or options[0]
    revision = hash(tuple((key, label(key)) for key in options))
    guide_key = f"grouped-guide-{lot}-{revision}"
    st.session_state[focus_key] = selected
    if st.session_state.get(guide_key) != selected:
        st.session_state[guide_key] = selected
    key = st.selectbox("Guía", options, format_func=label, key=guide_key,
                       on_change=select_review_guide, args=(guide_key, focus_key, held_key))
    group = groups[key]
    entries = group["entries"]
    pages = {entry["row"]["page_id"]: (entry["row"]["source"], entry["row"]["number"]) for entry in entries}
    docs = group["documents"]
    pages.update({item["page_id"]: (item["source"], item["number"]) for item in docs if item["page_id"] is not None})
    left, right = st.columns([2, 3])
    association_error = None
    with left:
        pid = None
        if pages:
            page_key = f"grouped-page-{lot}-{key}"
            if st.session_state.get(page_key) not in pages:
                st.session_state.pop(page_key, None)
            pid = st.selectbox("Archivo y página", sorted(pages, key=lambda i: (pages[i][0].casefold(), pages[i][1])),
                               format_func=lambda i: f"{pages[i][0]} · página {pages[i][1]}", key=page_key)
            try:
                show_document = st.session_state.get("work-tab", "").startswith("Revisar pendientes")
                page = guide_page(db, lot, key, group, pid, include_image=show_document)
                with st.container(key=f"preview-{lot}-{key}-{pid}"):
                    st.caption(f'{label(key)} · {page["source"]} · página {page["number"]}')
                    if show_document:
                        document_viewer(page["image"], key=f"advanced-viewer-{lot}-{pid}")
            except ValueError as exc:
                association_error = str(exc)
                st.error(association_error)
        else:
            st.info("No hay una página legible disponible.")
        if not association_error and pid is not None and (show_all or docs):
            if st.button("Agregar material", disabled=not actor, key=f"add-{pid}"):
                add_record(db, pid, actor)
                st.rerun()
    with right:
        if association_error:
            return
        for item in docs:
            if item["page_id"] is None or item["page_id"] == pid:
                document_panel(db, lot, item)
        if any(not item["resolved_at"] for item in docs) and not any(e["row"]["status"] == "Pendiente" for e in entries):
            if st.button("Dejar pendiente", key=f"defer-document-{lot}-{key}", disabled=not actor):
                event(db, lot, "dejar_pendiente_v05", actor, after={"guide": key, "page_id": pid, "effect": "Incidencia abierta; sin movimientos recuperados ni aprobación"})
                st.session_state[f"skip-guide-{lot}"] = (key, guide_order(key, group))
                st.rerun()
        if confirmations := sorted({e["data"]["operational_confirmation"] for e in entries
                                     if e["row"]["page_id"] == pid and e["data"].get("operational_confirmation")}):
            with st.expander("Ver respaldo de la sugerencia"):
                st.caption(" · ".join(confirmations))
        page_data = next((e["data"] for e in entries if e["row"]["page_id"] == pid), {})
        if page_data.get("date_rule_version"):
            st.caption("Fechas documentales · emisión " + (display_date(page_data.get("date_emission_document")) or "por verificar")
                       + " · salida " + (display_date(page_data.get("date_departure_document")) or "sin lectura verificable")
                       + " · llegada " + (display_date(page_data.get("date_arrival_document")) or "sin lectura verificable"))
        if manual_date_valid(page_data):
            confirmation = page_data["date_confirmation"]
            st.info(f'Fecha confirmada manualmente · {display_date(confirmation["value"])} · '
                    f'{confirmation["actor"]} · {display_timestamp(confirmation["at"])}')
            st.caption("Evidencia documental · " + confirmation["evidence"])
        elif page_data.get("date_emission_document"):
            st.caption("Origen de fecha · Lectura automática")
        proposal_panel(db, entries, pid)
        duplicate_panel(db, lot, group, actor)
        guide_form(db, lot, key, group, show_all, pid)
        special = {e["row"]["id"]: e for e in entries if e["row"]["page_id"] == pid and
                   ("duplicados" in e["alerts"] or e["data"].get("requires_individual_review")
                    or (show_all and e["row"]["status"] == "Aprobado"))}
        if special:
            with st.expander("Duplicados del lote y movimientos reabiertos o aprobados"):
                rid = st.selectbox("Movimiento", list(special),
                                   format_func=lambda i: special[i]["data"].get("desc") or str(i))
                edit_material(db, special[rid])


def export_controls(db, lot, entries, *, documents_pending=0):
    approved = sum(entry["state"] == "Aprobado" for entry in entries)
    pending = sum(entry["state"] not in ("Aprobado", OUTSIDE_INVENTORY) for entry in entries)
    review_download(db, lot, approved, actor, pending=pending, documents_pending=documents_pending)


def official_controls(db, lot, approved, export_key):
    current = reconcile_export(db, lot, catalog)
    historical = {row["Fila"] for row in current["notices"]}
    historical.update(row["Fila"] for row in current["blocked"] if row["Histórico"])
    emitted = sum(row["Histórico"] for row in current["blocked"])
    incorporated = sum(row.get("Incorporado", False) for row in current["blocked"])
    for column, (label, value) in zip(st.columns(4), (
        ("Aprobados del lote", approved), ("Coincidencias históricas", len(historical)),
        ("Excluidos del definitivo", len(current["blocked"])), ("Nuevos incorporables", len(current["eligible"])),
    )):
        column.metric(label, value)
    if emitted:
        st.info(f'{incorporated} movimientos con incorporación confirmada y '
                f'{emitted - incorporated} con archivos emitidos pendientes de confirmar incorporación. '
                f'El Excel del lote incluye los {approved} aprobados.')
    if approved and not current["eligible"]:
        st.info("No hay movimientos nuevos disponibles para incorporación. "
                "Puedes descargar todos los aprobados con Descargar Excel del lote.")
    if approved and actor and not catalog_error and st.button("Preparar archivo para incorporación",
                                                              disabled=not current["eligible"]):
        st.session_state[f"final-plan-{lot}"] = (current, actor)
    if request := st.session_state.get(f"final-plan-{lot}"):
        plan, reviewer = request
        st.markdown("**Conciliación para planilla madre**")
        st.write(f'{len(plan["eligible"])} movimientos disponibles para preparar el archivo.')
        if plan["blocked"]:
            st.warning(f'{len(plan["blocked"])} movimientos quedan excluidos por los motivos indicados.')
            st.dataframe([{k: v for k, v in row.items() if k in {"GD", "Material", "Motivo", "Evidencia"}}
                          for row in plan["blocked"]], hide_index=True, width="stretch")
        if plan["notices"]:
            st.info("Algunas filas están aprobadas en otros lotes. Verifica su incorporación antes de emitir.")
            st.dataframe(plan["notices"], hide_index=True, width="stretch")
        with st.form(f"final-export-{lot}"):
            verified = st.checkbox("Cotejé la planilla madre y verifiqué que las filas a emitir no están incorporadas.")
            confirm = st.form_submit_button("Generar archivo para incorporación",
                                            disabled=not plan["eligible"])
            cancel = st.form_submit_button("Cerrar conciliación")
        if cancel:
            st.session_state.pop(f"final-plan-{lot}", None)
            st.rerun()
        if confirm:
            try:
                if not verified or not actor or actor != reviewer or catalog_error:
                    raise ValueError("Identifícate y confirma el cotejo con la planilla madre antes de emitir.")
                _, ids = export_xlsx(db, lot, catalog, actor=actor, expected=plan)
                st.session_state.pop(f"final-plan-{lot}", None)
                st.session_state[f"export-result-{lot}"] = ("incorporación pendiente de confirmar", len(ids))
                st.session_state.pop(export_key, None)
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
            except (sqlite3.Error, OSError, TypeError, RuntimeError) as exc:
                failure(logging.ERROR, "excel.preparar_incorporacion", exc)
                st.error("No se pudo generar el Excel para incorporación. Consulta el diagnóstico técnico.")
    related = {eid for row in current["blocked"] for eid in row.get("Emisiones", ())}
    related_lots = {row["lot"] for row in db.execute(
        "SELECT lot FROM audit WHERE id IN (" + ",".join("?" for _ in related) + ")", tuple(related)
    )} if related else set()
    archived = {item["id"]: item for origin in related_lots | {lot} for item in archived_exports(db, origin)
                if origin == lot or item["id"] in related}
    if archived and actor:
        st.markdown("**Archivos emitidos y estado de incorporación**")
        options = sorted(archived, reverse=True)
        if st.session_state.get(export_key) not in options:
            st.session_state.pop(export_key, None)
        eid = st.selectbox("Archivo emitido", options, key=export_key,
                           format_func=lambda i: f'{display_timestamp(archived[i]["time"])} · '
                           f'{archived[i]["rows"]} movimientos · {archived[i]["state"]}')
        item = archived[eid]
        st.caption(f'Preparado por {item["actor"]}. Estado actual · {item["state"]}.')
        if st.checkbox("Habilitar descarga del archivo emitido seleccionado", key=f"archived-download-{lot}-{eid}"):
            archived_download(db, item["lot"], eid, actor)
            st.caption("La descarga queda separada de su incorporación. Las versiones no registradas por aplicaciones anteriores se conservan como desconocidas; no se inventan.")
        if item["purpose"] == "definitivo" and item["state"] != "Incorporado":
            with st.form(f"incorporation-{lot}-{eid}-{item['state']}"):
                verified = st.checkbox("Verifiqué en la planilla madre el estado real de este archivo")
                incorporate = st.form_submit_button("Confirmar incorporación a la planilla madre")
                unused = st.form_submit_button("Registrar que el archivo no fue incorporado")
            if incorporate or unused:
                try:
                    state = "Incorporado" if incorporate else "Sin incorporación"
                    confirm_export_state(db, item["lot"], eid, actor, state,
                                         confirmed=verified, expected=item["state"])
                    st.session_state.pop(f"final-plan-{lot}", None)
                    st.rerun()
                except (ValueError, sqlite3.Error) as exc:
                    st.error(str(exc))


def activate_lot(lot):
    previous = st.session_state.get("active-lot")
    if previous and previous != lot:
        st.session_state.pop(f"batch-plan-{previous}", None)
        st.session_state.pop(f"final-plan-{previous}", None)
    if previous != lot:
        st.session_state.pop("descarga-revision", None)
        st.session_state.pop("descarga-archivada", None)
        for widget in list(st.session_state):
            if widget.startswith("header-check-"):
                st.session_state.pop(widget, None)
    st.session_state["active-lot"] = lot
    st.session_state["requested-tab"] = "Descargar Excel" if lot else "Cargar guías"


def reset_upload():
    st.session_state["upload-revision"] = st.session_state.get("upload-revision", 0) + 1


def start_new_lot():
    activate_lot(None)
    reset_upload()
    st.session_state["show-history"] = False
    st.session_state.pop("history-lot", None)
    st.session_state.pop("material-drafts", None)
    st.session_state.pop("material-editor-inputs", None)
    st.session_state.pop("shared-drafts", None)


def show_history():
    st.session_state["show-history"] = True


def select_history():
    if lot := st.session_state.get("history-lot"):
        activate_lot(lot)


def main(db, *, searching=False):
    with st.sidebar.expander("Herramientas avanzadas"):
        advanced = st.checkbox("Usar revisión avanzada", key="advanced-review",
                               help="Para consultar auditoría y atender casos especiales.")
    st.sidebar.button("Nuevo lote", on_click=start_new_lot)
    st.sidebar.button("Consultar lotes anteriores", on_click=show_history)
    if st.session_state.get("show-history"):
        scopes = [patio or ALL_LOTS] + [x for x in (*PATIO_LABELS, NO_PATIO, ALL_LOTS) if x != (patio or ALL_LOTS)]
        scope = st.sidebar.selectbox("Filtrar lotes por", scopes, key=f"history-scope-{patio}")
        lots = lots_for_patio(db, scope)
        if lots:
            if st.session_state.get("history-lot") not in lots:
                st.session_state.pop("history-lot", None)
            st.sidebar.selectbox("Lote anterior", list(lots), index=None, key="history-lot",
                                 placeholder="Selecciona un lote",
                                 format_func=lambda i: f"{lots[i]} · {i[:8]}", on_change=select_history)
        else:
            st.sidebar.info("No hay lotes para este filtro. Puedes consultar todos.")
    lot = st.session_state.get("active-lot")
    item = db.execute("SELECT * FROM lots WHERE id=?", (lot,)).fetchone() if lot else None
    snapshot = None
    if item is not None:
        st.sidebar.caption(f'Lote activo · {item["name"]} · {lot[:8]}')
        if item["status"] == "En proceso":
            st.sidebar.info("Este lote sigue en proceso. Consulta de nuevo cuando termine la carga.")
        else:
            if actor and not searching:
                sync_document_exceptions(db, lot)
            snapshot = review_snapshot(db, lot, catalog)
            st.sidebar.metric("Movimientos aprobados", sum(e["state"] == "Aprobado" for e in snapshot["entries"].values()))
            st.sidebar.caption(f'{sum(e["state"] not in ("Aprobado", OUTSIDE_INVENTORY) for e in snapshot["entries"].values())} movimientos pendientes')
    pending = 0
    if snapshot:
        pending = (snapshot["interventions"] if advanced else
                   sum(requires_decision(group) for group in snapshot["groups"].values()))
    review_label = f"Revisar pendientes ({pending})"
    requested = st.session_state.pop("requested-tab", None)
    if requested:
        st.session_state["work-tab"] = review_label if requested == "Revisar pendientes" else requested
    elif st.session_state.get("work-tab", "").startswith("Revisar pendientes ("):
        st.session_state["work-tab"] = review_label
    upload, validation, summary, search = st.tabs(
        ["Cargar guías", review_label, "Descargar Excel", SEARCH_TAB], key="work-tab", on_change="rerun"
    )
    if search.open:
        with search:
            search_panel(db)
    if notice := st.session_state.pop("operator-notice", None): st.success(notice)
    with upload:
        if message := st.session_state.pop("duplicate-upload-notice", None):
            st.info(message)
        st.subheader("Cargar guías")
        st.write("Selecciona PDF, imágenes o ZIP. Cada carga crea un lote independiente. La lectura se hace en este equipo.")
        files = st.file_uploader("Guías", type=["zip","pdf","png","jpg","jpeg","tif","tiff","webp","bmp"],
                                 key=f'upload-{st.session_state.get("upload-revision", 0)}', accept_multiple_files=True)
        if not actor:
            st.caption("Indica tu Nombre y Patio en el panel lateral para comenzar.")
        if st.button("Procesar", disabled=not (files and actor), type="primary"):
            try:
                with st.spinner("Leyendo las guías y guardando el lote…"):
                    activate_lot(process_uploads(db, ((f.name, f.getvalue()) for f in files), actor))
                    st.session_state["requested-tab"] = "Revisar pendientes"
                    reset_upload(); st.session_state["show-history"] = False
                st.rerun()
            except DuplicateUpload as exc:
                activate_lot(exc.lot)
                st.session_state["requested-tab"] = "Cargar guías"
                st.session_state["duplicate-upload-notice"] = str(exc)
                reset_upload()
                st.rerun()
            except sqlite3.Error as exc:
                failure(logging.ERROR, "sqlite.guardar_carga", exc)
                st.error("La carga no pudo completar el guardado. Consulta los lotes anteriores antes de reintentar.")
            except (ValueError, OSError) as exc:
                st.error(f"No se completó la carga: {exc}. Consulta el lote antes de reintentar.")
        if snapshot:
            for col,(name,value) in zip(st.columns(3),[("Guías detectadas",snapshot["guides"]),("Movimientos extraídos",len(snapshot["entries"])),("Incidencias documentales",snapshot["document_count"])]):col.metric(name,value)
            st.caption(f'{item["pages"]} páginas procesadas · {item["errors"]} errores de lectura')
            counts=db.execute("SELECT after_json FROM audit WHERE lot=? AND action='resumen_de_carga' ORDER BY id DESC LIMIT 1",(lot,)).fetchone()
            if counts:
                counts=json.loads(counts[0]);st.caption(f'{counts["archivos_seleccionados"]} archivos seleccionados · {counts["documentos"]} documentos únicos · {counts["duplicados_omitidos"]} copias idénticas omitidas')
    if snapshot is None:
        for tab in (validation,summary):
            with tab:st.info("Carga un archivo o selecciona un lote anterior.")
        return
    coverage_pages = page_coverage(db, lot, snapshot)
    missing = [p for p in coverage_pages if p["Estado"] == "Sin movimientos · revisar página"]
    open_files = [i for i in snapshot["open_documents"] if i["page_id"] is None]
    open_pages = {i["page_id"] for i in snapshot["open_documents"] if i["page_id"] is not None}
    incomplete = len(open_pages | {p["id"] for p in missing}) + len(open_files)
    interrupted = item["status"] == "Interrumpido"
    with validation:
        if interrupted:
            st.warning("El procesamiento está incompleto. Revisa el documento antes de utilizar el lote.")
        if incomplete:
            st.warning("Hay incidencias documentales. Coteja las páginas señaladas antes de dar por revisado el lote.")
        for issue in open_files:
            st.error(f'{issue["source"]} · archivo incompleto: {issue["detail"]}')
        with st.expander("Cobertura por documento y página", expanded=bool(missing),
                         key=f"coverage-{lot}", on_change="rerun") as coverage:
            st.dataframe([{k: v for k, v in p.items() if k != "id"} for p in coverage_pages],
                         hide_index=True, width="stretch")
            affected = [p for p in coverage_pages if p["id"] in open_pages or p in missing]
            if affected:
                selected = st.selectbox("Página que requiere revisión", affected,
                                        format_func=lambda p: f'{p["Archivo"]} · página {p["Página"]}')
                pid = selected["id"]
                if validation.open and coverage.open:
                    preview = db.execute("SELECT image FROM pages WHERE id=? AND lot=?", (pid,lot)).fetchone()
                    document_viewer(preview[0] if preview else None, key=f"coverage-viewer-{lot}-{pid}")
                issue = next((i for i in snapshot["documents"] if i["page_id"] == pid), None)
                if st.button("Agregar un material leído en la página", key=f"manual-{lot}-{pid}", disabled=not actor):
                    add_record(db, pid, actor)
                    st.rerun()
                if issue and selected["Movimientos"] and not issue["resolved_at"]:
                    for entry in db.execute("SELECT after_json FROM audit WHERE lot=? AND source=? AND page=? AND action='texto_pdf_no_verificado' ORDER BY id DESC LIMIT 1",
                                            (lot, selected["Archivo"], selected["Página"])):
                        alternatives = json.loads(entry[0]).get("filas", [])
                        if alternatives:
                            st.caption("Lectura alternativa del PDF para cotejar con la imagen")
                            st.dataframe([{"Material": r.get("desc"), "Cantidad": r.get("signed"), "Unidad": r.get("unit")} for r in alternatives], hide_index=True)
                    if st.button("Confirmar que todas las filas están registradas", key=f"conciliar-{pid}", disabled=not actor):
                        try:
                            resolve_document(db, lot, issue["id"], actor, f"Cotejé en la página {selected['Página']} del archivo todas las filas con la imagen original.",
                                             disposition="Filas cotejadas en la página")
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
                if issue and not selected["Movimientos"]:
                    reason = st.text_input("Motivo para descartar esta página", key=f"motivo-{pid}")
                    if st.button("Descartar página sin movimientos", key=f"excluir-{pid}", disabled=not (actor and reason.strip())):
                        try:
                            resolve_document(db, lot, issue["id"], actor, reason, disposition="Excluida con motivo")
                            st.rerun()
                        except ValueError as exc:
                            st.error(str(exc))
        if advanced:
            review(db, lot, snapshot)
        else:
            review_guides(db, lot, snapshot, actor, catalog, catalog_error=catalog_error,
                          show_document=validation.open)
    with summary:
        entries=list(snapshot["entries"].values());approved=[e for e in entries if e["state"]=="Aprobado"]
        for col,(name,value) in zip(st.columns(3),[("Movimientos aprobados",len(approved)),("Movimientos pendientes",sum(e["state"] not in ("Aprobado", OUTSIDE_INVENTORY) for e in entries)),("Páginas procesadas",item["pages"])]):col.metric(name,value)
        if snapshot["document_count"]:st.warning("El lote tiene guías incompletas: no hay cobertura documental completa.")
        export_controls(db,lot,entries,documents_pending=incomplete + int(interrupted))
        if advanced and actor and st.session_state.get("work-tab") == "Descargar Excel":
            archives = {entry["id"]: entry for entry in archived_exports(db, lot)}
            if archives:
                with st.expander("Excel emitidos"):
                    emission = st.selectbox("Archivo archivado", tuple(archives),
                                            format_func=lambda i: f'{display_timestamp(archives[i]["time"])} · '
                                                                  f'{archives[i]["rows"]} movimientos')
                    archived_download(db, lot, emission, actor)
        coverage=documentary_coverage(db,lot)
        if coverage:
            st.markdown("**Historial de incidencias documentales**")
            st.caption("Cerrar una incidencia no acredita recuperación de materiales ni incorporación a la planilla madre.")
            st.dataframe([{k:v for k,v in r.items() if k!="id"} for r in coverage],hide_index=True,width="stretch")
        documented = approved + [e for e in entries if e["state"] == OUTSIDE_INVENTORY]
        if documented:
            with st.expander("Ver movimientos y efectos por patio"):
                st.dataframe([display_record(e["data"]) | {
                    "Movimiento": LABELS[e["movement"]["clase"]],
                    "Efecto por patio": " · ".join(f'{effect["patio"]} {effect["cantidad"]:+g} {effect["unidad"]}'
                                                    for effect in e["inventory_effects"]) or "Sin efecto"
                } for e in documented], hide_index=True, width="stretch")
    if advanced:
        with st.sidebar.expander("Ver historial"):
            events=[dict(r) for r in db.execute(
                "SELECT id,time,actor,action,page,record_id,"
                "json_extract(after_json,'$.contexto_operador.patio') AS patio,"
                "json_extract(after_json,'$.contexto_operador.resultado') AS resultado "
                "FROM audit WHERE lot=? ORDER BY id DESC",(lot,))]
            st.caption("Lecturas originales, correcciones y decisiones. Las alertas vigentes están en Revisar pendientes.")
            st.dataframe([{"Fecha":display_timestamp(e["time"]),"Nombre":e["actor"],"Patio":e["patio"],
                           "Acción":e["action"],"Movimiento":e["record_id"],"Resultado":e["resultado"],
                           "Página":e["page"]} for e in events],hide_index=True)
            if st.checkbox("Mostrar detalle técnico de auditoría", key=f"audit-detail-{lot}"):
                events=[dict(r) for r in db.execute("SELECT * FROM audit WHERE lot=? ORDER BY id DESC",(lot,))]
                st.json(events)
                st.download_button("Descargar auditoría JSON", json.dumps(events,ensure_ascii=False,indent=2),f"Auditoria_{lot[:8]}.json","application/json")

searching = (st.session_state.get("requested-tab") or st.session_state.get("work-tab")) == SEARCH_TAB
try:
    db = connect_search(database) if searching else connect_existing(database)
except (DatabaseStartupError, sqlite3.Error) as exc:
    failure(logging.ERROR, "sqlite.abrir", exc)
    st.error(f"No se pudo iniciar Guías de Patios. {exc}")
    st.stop()

with closing(db):
    try:
        main(db, searching=searching)
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", 0) & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            failure(logging.ERROR, "sqlite.operacion", exc)
            raise
        failure(logging.WARNING, "sqlite.ocupada", exc)
        st.warning("Otra sesión está guardando cambios. Espera un momento y recarga el lote.")
        if st.button("Recargar lote"):
            st.rerun()
