"""The operator's guide-by-guide review, backed by the same approval policy."""
from datetime import date
from decimal import Decimal
import sqlite3

import pandas as pd
import streamlit as st

from document_viewer import document_viewer
from material_categories import category_options
from inventory_routes import LABELS, OUTSIDE_INVENTORY
from review_confirmation import header_review_context, manual_emission_required
from review_policy import READY, residual_confirmation_needed, structure_issue
from observation_routes import review_routes
from store import (ReviewConflict, correct_guide, event, guide_document_choices, guide_header_impact, guide_page,
                   guide_reopened_for, reopen_guide_approvals)


def requires_decision(group):
    return (any(entry["row"]["status"] == "Pendiente" and entry["state"] != OUTSIDE_INVENTORY for entry in group["entries"])
            or any(not item["resolved_at"] for item in group["documents"]))


def display_date(value):
    try:
        return date.fromisoformat(value).strftime("%d-%m-%Y")
    except (TypeError, ValueError):
        return ""


HEADER_LABELS = {"date": "Fecha (DD-MM-AAAA)", "origin": "Origen", "dest": "Destino",
                 "carrier": "Transportista"}
MATERIAL_LABELS = {"Material": "desc", "Cantidad": "signed", "Unidad": "unit", "Categoría": "category"}


def header_readings(entries, field):
    return list(dict.fromkeys(entry["data"][field] for entry in entries if entry["data"].get(field)))


def displayed_values(entries):
    return {field: readings[0] for field in HEADER_LABELS
            if len(readings := header_readings(entries, field)) == 1}


def amount_label(value):
    return format(Decimal(str(value)), "f").replace(".", ",") if isinstance(value, (int, float)) else ""


def material_row(entry, multiple_pages):
    data = entry["data"]
    observations = list(entry["alerts"].values())
    for reference in entry["movement"]["referencias_centros"]:
        if reference["difiere"]:
            observations.append(f'Patio habitual de {reference["centro"]}: {reference["patio"]}. Se conserva el recorrido de la guía.')
    if data.get("notes"):
        observations.append(str(data["notes"]))
    if "cantidad" in entry["alerts"] and data.get("qty"):
        observations.append(f'Lectura de cantidad: {data["qty"]}')
    if "unidad" in entry["alerts"] and data.get("unit_raw"):
        observations.append(f'Lectura de unidad: {data["unit_raw"]}')
    return ({"Página": entry["row"]["number"]} if multiple_pages else {}) | {
        "Material": data.get("desc") or "",
        "Cantidad": amount_label(data.get("signed")),
        "Unidad": data.get("unit") or "",
        "Categoría": data.get("category") or "Por clasificar",
        "Movimiento": LABELS[entry["movement"]["clase"]],
        "Estado": (OUTSIDE_INVENTORY if entry["state"] == OUTSIDE_INVENTORY else entry["row"]["status"]),
        "Alertas y observaciones": " · ".join(dict.fromkeys(observations)),
    }


def edit_guide(group, page_id, scope, choices, draft, multiple_pages):
    entries = group["entries"]
    saved_shared, saved_materials = draft.get("shared", {}), draft.get("materials", {})
    values = displayed_values(entries)
    selected = [entry for entry in entries
                if entry["row"]["page_id"] == page_id and entry["row"]["status"] == "Pendiente" and entry["state"] != OUTSIDE_INVENTORY]
    shared = {}
    route_pending, alternatives = review_routes(entries)
    fields = HEADER_LABELS
    entered = {}
    if alternatives:
        saved_route = (saved_shared.get("origin"), saved_shared.get("dest"))
        selected_route = st.selectbox("Recorrido que confirma el documento", alternatives,
                                      index=alternatives.index(saved_route) if saved_route in alternatives else None,
                                      format_func=lambda pair: " → ".join(pair), key=f"{scope}-recorrido")
        if selected_route:
            shared.update(zip(("origin","dest"), selected_route))
        fields = {field: HEADER_LABELS[field] for field in ("date", "carrier")}
    for field, label in fields.items():
        readings = header_readings(entries, field)
        rendered = [display_date(value) if field == "date" else value for value in readings]
        if field in choices:
            options = choices[field]
            if rendered:
                st.caption(f"{label.split(' (')[0]} actual · " + " / ".join(rendered))
            saved = saved_shared.get(field)
            value = st.selectbox(f"¿Cuál {label.split(' (')[0].lower()} corresponde?", options,
                                 index=options.index(saved) if saved in options else None,
                                 placeholder="Elige una lectura o deja pendiente",
                                 format_func=display_date if field == "date" else str,
                                 key=f"{scope}-{field}")
            if value:
                shared[field] = value
            continue
        original = values.get(field)
        if len(rendered) > 1:
            st.caption(f"{label.split(' (')[0]} por movimiento · " + " / ".join(rendered))
        default = display_date(original) if field == "date" else original or ""
        saved = saved_shared.get(field)
        restored = (display_date(saved) or saved) if field == "date" else saved
        value = st.text_input(label, value=restored if restored is not None else default,
                              key=f"{scope}-{field}").strip()
        entered[field] = value
        if value and value != default:
            shared[field] = value
    if entered.get("date") and "date" not in shared and any(
            manual_emission_required(entry["data"]) or not entry["data"].get("date") for entry in selected):
        if st.checkbox("Confirmo la fecha de emisión que figura en la página", key=f"{scope}-confirmar-fecha",
                       value="date" in saved_shared):
            shared["date"] = entered["date"]
    if route_pending and not alternatives and all(entered.get(field) for field in ("origin", "dest")):
        if st.checkbox("Confirmo este recorrido según el documento", key=f"{scope}-confirmar-recorrido"):
            shared.update({field: entered[field] for field in ("origin", "dest")})

    editable_ids = {entry["row"]["id"] for entry in selected}
    readonly = [material_row(entry, multiple_pages) for entry in entries if entry["row"]["id"] not in editable_ids]
    if readonly:
        st.caption("Movimientos aprobados o de otra página · solo consulta")
        st.dataframe(readonly, hide_index=True, width="stretch")

    if not selected:
        return shared, {}
    initial = [material_row(entry, multiple_pages) | {"Fila": entry["row"]["id"]} for entry in selected]
    restored_rows = []
    for row in initial:
        edits = saved_materials.get(row["Fila"], {})
        restored_rows.append(row | {label: edits[field] for label, field in MATERIAL_LABELS.items() if field in edits})
    active_categories = category_options()
    categories = list(dict.fromkeys([*active_categories, *(row["Categoría"] for row in initial)]))
    result = st.data_editor(pd.DataFrame(restored_rows), hide_index=True, width="stretch",
                            key=f"{scope}-materiales", disabled=["Fila", "Página", "Estado", "Movimiento", "Alertas y observaciones"],
                            column_config={"Fila": None, "Cantidad": st.column_config.TextColumn("Cantidad"),
                                           "Categoría": st.column_config.SelectboxColumn(
                                               "Categoría", options=categories)})
    by_id = {row["Fila"]: row for row in initial}
    entries_by_id = {entry["row"]["id"]: entry for entry in selected}
    changes = {}
    for row in result.to_dict("records"):
        old = by_id[row["Fila"]]
        changed = {field: row[label].strip() for label, field in MATERIAL_LABELS.items()
                   if isinstance(row[label], str) and row[label].strip() and row[label] != old[label]}
        entry = entries_by_id[row["Fila"]]
        alerts = entry["alerts"]
        material_fields = ("Material", "Cantidad", "Unidad")
        saved = saved_materials.get(row["Fila"], {})
        if (structure_issue(entry["data"]) or entry["data"].get("material_review_pending")) and all(
                row[label] for label in material_fields):
            if st.checkbox(f'Cotejé material, cantidad y unidad · {row["Material"]}',
                           key=f'{scope}-{row["Fila"]}-estructura',
                           value=all(MATERIAL_LABELS[label] in saved for label in material_fields)):
                changed.update({MATERIAL_LABELS[label]: row[label] for label in material_fields})
        for label, alert in (("Cantidad", "cantidad"), ("Unidad", "unidad")):
            if alert in alerts and old[label] and MATERIAL_LABELS[label] not in changed:
                if st.checkbox(f'Confirmo {label.lower()} {old[label]} · {old["Material"]}',
                               key=f'{scope}-{row["Fila"]}-{alert}', value=MATERIAL_LABELS[label] in saved):
                    changed[MATERIAL_LABELS[label]] = old[label]
        if changed:
            changes[row["Fila"]] = changed
    return shared, changes


def record_decision(db, lot, key, group, page, actor, decision):
    previous = [{"id": e["row"]["id"], "versión": e["row"]["version"],
                 "valores": {field: e["data"].get(field) for field in
                             ("date", "origin", "dest", "desc", "signed", "unit")}}
                for e in group["entries"]]
    event(db, lot, "decisión_guía_v053", actor,
          source=page["source"] if page else None, page=page["number"] if page else None,
          before={"guía": key, "movimientos": previous},
          after={"guía": key, "decisión": decision, "movimientos_modificados": []})


def mixed_header_actions(group, impact, changes, choices, route_pending, scope, *, enabled):
    fields = {"date": "Fecha", "origin": "Origen", "dest": "Destino", "carrier": "Transportista"}
    affected = impact["affected"]
    count = len(affected)
    subject = "1 movimiento aprobado" if count == 1 else f"{count} movimientos aprobados"
    st.warning(f"Este cambio de encabezado afecta a {subject}. El encabezado debe coincidir en toda la guía.")
    for entry in group["entries"]:
        row = entry["row"]
        if row["id"] not in affected:
            continue
        details = []
        for field, change in affected[row["id"]].items():
            old, new = change["anterior"], change["propuesto"]
            if field == "date":
                old, new = display_date(old), display_date(new)
            details.append(f'{fields[field]} · {old or "Sin dato"} → {new or "Sin dato"}')
        st.text(f'{entry["data"].get("desc") or "Material sin lectura"} · página {row["number"]}'
                f' · movimiento {row["id"]}\n' + "\n".join(details))
    compatible = impact["compatible"]
    pending_action = False
    if (impact["coherent"] and (compatible or changes) and set(choices) <= compatible.keys()
            and (not route_pending or {"origin", "dest"} <= compatible.keys())):
        st.caption("Puedes guardar las correcciones pendientes y conservar el encabezado aprobado. Confirma después con Sí.")
        pending_action = st.button("Corregir solo los pendientes", key=f"solo-pendientes-{scope}",
                                   disabled=not enabled)
    st.caption("Si necesitas cambiar el encabezado, reabre las filas indicadas. Saldrán del Excel hasta que las confirmes otra vez.")
    reopen = st.button("Revisar nuevamente los aprobados", key=f"reabrir-mixta-{scope}",
                       disabled=not enabled)
    return pending_action, reopen


def review_guides(db, lot, snapshot, actor, catalog, *, catalog_error=False, show_document=True):
    groups = snapshot["groups"]
    deferred = st.session_state.setdefault(f"aplazadas-{lot}", set())
    focus = f"guia-activa-v053-{lot}"
    editing = f"editar-guia-v053-{lot}"
    draft_key = f"borrador-reapertura-{lot}"
    rendered_key = f"guia-leida-{lot}"
    if notice := st.session_state.pop(f"resultado-v053-{lot}", ""):
        st.success(notice)
    label = lambda key: f"GD {key[1]}" if key[0] == "gd" else "Guía sin folio legible"
    rendered = st.session_state.get(rendered_key)
    if rendered:
        last_key, last_versions = rendered
        latest = {entry["row"]["id"]: entry["row"]["version"]
                  for entry in groups.get(last_key, {}).get("entries", ())}
        if last_versions != latest:
            st.session_state.pop(editing, None)
            st.session_state.pop(draft_key, None)
            st.session_state.pop(rendered_key, None)
            st.warning(f"{label(last_key)} cambió en otra sesión. Se recargaron los datos guardados. "
                       "Revisa el estado actualizado antes de confirmar.")

    def order(key):
        group = groups[key]
        rows = [e["row"] for e in group["entries"]] + list(group["documents"])
        first = min(((row["source"], row["number"] or 0) for row in rows), default=("", 0))
        return any(e["state"] not in (READY, "Aprobado", OUTSIDE_INVENTORY) for e in group["entries"]), first

    all_pending = sorted((key for key, group in groups.items() if requires_decision(group)), key=order)
    options = [key for key in all_pending if key not in deferred]
    if not options:
        if all_pending:
            st.info(f"Quedan {len(all_pending)} guías pendientes.")
            if st.button("Volver a las guías pendientes"):
                deferred.clear()
                st.rerun()
        else:
            st.info("No quedan movimientos pendientes en esta vista. Consulta la cobertura por página.")
        return

    current = st.session_state.get(focus)
    key = st.selectbox("Guía", options, index=options.index(current) if current in options else 0,
                       format_func=label, key=f"guia-v053-{lot}-{hash(tuple(options))}-{current}")
    st.session_state[focus] = key
    group = groups[key]
    entries = group["entries"]
    versions = {entry["row"]["id"]: entry["row"]["version"] for entry in entries}
    st.session_state[rendered_key] = (key, versions)
    pending = [entry for entry in entries if entry["row"]["status"] == "Pendiente" and entry["state"] != OUTSIDE_INVENTORY]
    pages = {entry["row"]["page_id"] for entry in entries}
    pages.update(item["page_id"] for item in group["documents"] if item["page_id"] is not None)
    left, right = st.columns((1, 1.2))
    page = None
    with left:
        try:
            documents = {pid: guide_page(db, lot, key, group, pid, include_image=False) for pid in pages}
        except ValueError as exc:
            st.error(str(exc))
            return
        ordered_pages = sorted(documents, key=lambda pid: (documents[pid]["source"], documents[pid]["number"]))
        if len(ordered_pages) > 1:
            pid = st.selectbox("Página del documento", ordered_pages, key=f"page-v053-{lot}-{key}",
                               format_func=lambda pid: f'{documents[pid]["source"]} · {documents[pid]["number"]}')
        else:
            pid = ordered_pages[0] if ordered_pages else None
        page = documents.get(pid)
        if page and show_document:
            preview = db.execute("SELECT image FROM pages WHERE id=? AND lot=?", (pid, lot)).fetchone()
            document_viewer(preview[0] if preview else None, key=f"guide-viewer-{lot}-{pid}")
        if page is None:
            st.warning("No hay una página legible para confirmar.")

    with right:
        values = displayed_values(entries)
        st.subheader(f'{label(key)} · {display_date(values.get("date")) or "Fecha pendiente"}')
        st.markdown(f'**{values.get("origin") or "Origen pendiente"} → {values.get("dest") or "Destino pendiente"}**')
        if values.get("carrier"):
            st.caption(f'Transportista · {values["carrier"]}')
        is_editing = st.session_state.get(editing) == key
        if entries and not is_editing:
            st.dataframe([material_row(entry, len(pages) > 1) for entry in entries],
                         hide_index=True, width="stretch")
        open_document = any(not item["resolved_at"] for item in group["documents"])
        choices = guide_document_choices(group)
        alerts = {kind for entry in pending for kind in entry["alerts"]}
        if choices:
            for field, values in choices.items():
                names = {"date": "fechas", "origin": "orígenes", "dest": "destinos"}
                readings = [display_date(value) if field == "date" else value for value in values]
                st.warning(f"La guía presenta {names[field]} distintos: " + " / ".join(readings) + ".")
        route_pending, _ = review_routes(group["entries"])
        if route_pending:
            seen = set()
            for entry in pending:
                data = entry["data"]
                if not data.get("route_observation"):
                    continue
                observation = data["route_observation"]
                if (observation["file"], observation["page"]) in seen:
                    continue
                seen.add((observation["file"], observation["page"]))
                st.warning(observation.get("reason") or "La guía contiene recorridos distintos entre sus páginas.")
                for item in observation["observations"]:
                    st.text(item["literal"])
                    suggestions = [candidate["name"] for side in ("origin","dest")
                                   for candidate in item[side].get("candidates", [])
                                   if item[side].get("method") not in ("exacta","alias cotejado")]
                    if suggestions:
                        st.caption("Lecturas para cotejar · " + " / ".join(dict.fromkeys(suggestions)))
                header = observation["header"]
                st.caption("Encabezado · " + " → ".join((header.get("origin_document") or "Origen sin lectura",
                           header.get("dest_raw") or header.get("shipping_dest_raw") or "Destino sin lectura")))
        if "patio" in alerts and not route_pending:
            readings = {}
            for entry in pending:
                data = entry["data"]
                for field in data.get("route_header_issues", {}):
                    literals = [e["raw"] for e in data.get("route_header_evidence", {}).get(field, [])]
                    if literals:
                        readings.setdefault(field, []).extend(literals)
            for field, literals in readings.items():
                st.caption(f'{HEADER_LABELS[field]} leído · ' + " / ".join(dict.fromkeys(literals)))
        if "patio" in alerts and not route_pending and not ({"origin", "dest"} & choices.keys()):
            st.warning("Movimiento indeterminado. En No, coteja el origen y el destino con la guía. "
                       "La confirmación de la categoría no resuelve el recorrido.")
        if "fecha" in alerts and "date" not in choices:
            st.warning("Confirma la fecha de emisión de la guía.")
        if "cantidad" in alerts:
            st.warning("Hay una cantidad dudosa. Corrígela solo si puedes leerla en el documento.")
        if "unidad" in alerts:
            st.warning("Confirma la unidad del material.")
        if "categoría" in alerts:
            st.warning("Falta confirmar la categoría de un material.")
        if "duplicados" in alerts:
            st.warning("Hay un posible duplicado. Los movimientos coincidentes quedarán pendientes.")
        if open_document:
            st.warning("La guía requiere una copia legible o completa.")
        elif "documento" in alerts:
            st.warning("Hay materiales que aún necesitan cotejo.")
        if not actor:
            st.caption("Indica tu Nombre y Patio para confirmar la guía.")
        st.markdown("**¿Está correcta esta guía?**")
        scope = f"v053-{lot}-{key}-{pid}-{hash(tuple((e['row']['id'], e['row']['version']) for e in entries))}"
        shared, changes = {}, {}
        if is_editing and pending:
            draft = st.session_state.get(draft_key, {})
            if (draft.get("guide"), draft.get("page"), draft.get("versions")) != (key, pid, versions):
                draft = {}
            shared, changes = edit_guide(group, pid, scope, choices, draft, len(pages) > 1)
        residual_confirmed = []
        for entry in pending:
            row = entry["row"]
            if row["page_id"] != pid:
                continue
            edits = changes.get(row["id"], {})
            data = entry["data"] | edits
            material = data.get("desc")
            changed_material = "desc" in edits or "category" in edits
            if (material and data.get("category") == "Otros"
                    and (changed_material or residual_confirmation_needed(data))
                    and st.checkbox(f"Confirmo la categoría Otros · {material}",
                                    key=f'{scope}-otros-{row["id"]}-{hash(material)}', disabled=not actor)):
                residual_confirmed.append(row["id"])
        ready = sum(entry["state"] == READY for entry in pending)
        reopened = any(guide_reopened_for(entry["data"], lot, key) for entry in pending)
        mixed = any(entry["row"]["status"] == "Aprobado" for entry in entries)
        impact, invalid_header = None, False
        if mixed and shared:
            try:
                impact = guide_header_impact(group, shared)
            except ValueError as exc:
                invalid_header = True
                st.warning(str(exc))
        affected = bool(impact and impact["affected"])
        allowed = bool(actor and page and pending and not catalog_error)
        pending_only, reopen = False, False
        if affected:
            pending_only, reopen = mixed_header_actions(group, impact, changes, choices, route_pending,
                                                        scope, enabled=allowed)
        if reopen:
            try:
                result = reopen_guide_approvals(db, lot, key, versions, actor, shared, page_id=pid, unit_catalog=catalog)
            except ValueError as exc:
                st.error(str(exc))
                return
            except sqlite3.Error:
                st.error("No se pudieron reabrir los movimientos. Vuelve a intentarlo.")
                return
            st.session_state[draft_key] = {"guide": key, "page": pid, "versions": result["versions"],
                                           "shared": shared, "materials": changes}
            st.session_state.pop(rendered_key, None)
            count = len(result["ids"])
            notice = "Volvió a revisión 1 movimiento." if count == 1 else f"Volvieron a revisión {count} movimientos."
            st.session_state[f"resultado-v053-{lot}"] = f"{notice} Coteja el encabezado y pulsa Sí."
            st.rerun()
        if ready and ready < len(pending) and not is_editing:
            st.caption(f"Se confirmarán {ready} de {len(pending)} movimientos.")
        left_button, right_button = st.columns(2)
        confirm = left_button.button("Sí", key=f"si-{scope}", type="primary",
                                     disabled=not (allowed and not affected and not invalid_header
                                                   and (ready or reopened or shared or changes or residual_confirmed)
                                                   and set(choices) <= shared.keys()
                                                   and (not route_pending or {"origin", "dest"} <= shared.keys())))
        correct = not is_editing and right_button.button("No", key=f"no-{scope}",
                                                         disabled=not (actor and page and pending))
        postpone = False
        if is_editing or open_document or alerts:
            postpone = st.button("Dejar pendiente", key=f"aplazar-{scope}", disabled=not actor)
        if correct:
            record_decision(db, lot, key, group, page, actor, "No")
            st.session_state[editing] = key
            st.rerun()
        if postpone:
            record_decision(db, lot, key, group, page, actor, "Pendiente")
            deferred.add(key)
            st.session_state.pop(editing, None)
            st.session_state.pop(focus, None)
            st.session_state.pop(draft_key, None)
            st.rerun()
        if confirm or pending_only:
            effective_shared = impact["compatible"] if pending_only else shared
            try:
                result = correct_guide(db, lot, key, versions, actor, shared, changes,
                                       approve=not pending_only, guided_confirmation=True, visible_header=True,
                                       pending_only=pending_only, header_confirmed=bool(effective_shared),
                                       page_id=pid, unit_catalog=catalog, residual_confirmed=residual_confirmed,
                                       header_context=header_review_context(lot, key, versions) | {"page_id": pid})
            except ReviewConflict:
                # The next run compares the displayed versions and reopens the latest state.
                st.rerun()
            except ValueError as exc:
                st.error(str(exc))
                return
            except sqlite3.Error:
                st.error("La decisión no se guardó. Vuelve a intentarlo.")
                return
            st.session_state.pop(editing, None)
            st.session_state.pop(draft_key, None)
            st.session_state.pop(rendered_key, None)
            if pending_only:
                st.session_state[f"resultado-v053-{lot}"] = (
                    "Correcciones de pendientes guardadas. Pulsa Sí para confirmar los movimientos que estén listos.")
                st.rerun()
            approved = len(result["approved"])
            remaining = len(pending)-approved
            if not remaining and not open_document:
                rest = options[options.index(key)+1:] + options[:options.index(key)]
                st.session_state[focus] = rest[0] if rest else None
            if approved:
                notice = f"{label(key)} · {approved} de {len(pending)} movimientos confirmados."
                st.session_state[f"resultado-v053-{lot}"] = notice
            else:
                st.session_state[f"resultado-v053-{lot}"] = f"{label(key)} · cambios registrados. La guía sigue pendiente."
            st.rerun()

