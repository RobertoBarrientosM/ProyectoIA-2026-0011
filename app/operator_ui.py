"""Operator views shared by the three-stage Streamlit workflow."""
import json,sqlite3
import logging
from base64 import b64encode
from uuid import uuid4
import pandas as pd
import streamlit as st
from operator_actions import save_categories,resolve_duplicate,operational_summary
from review_downloads import prepare_archived, prepare_review
from technical_log import failure

# Send bytes only over the requesting session's Streamlit connection. The browser keeps
# the Blob briefly, so there is no globally retrievable XLSX URL or temporary server file.
_browser_excel = st.components.v2.component(
    "excel_de_la_sesion",
    html="<span hidden></span>",
    js="""
    export default function({ parentElement, data }) {
        const state = parentElement.querySelector("span");
        if (!data || state.dataset.transfer === data.transfer) return;
        state.dataset.transfer = data.transfer;
        const bytes = Uint8Array.from(atob(data.xlsx), value => value.charCodeAt(0));
        const blob = new Blob([bytes], {
            type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        });
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        link.href = url;
        link.download = data.name;
        state.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 15000);
    }
    """,
)


def excel_button(label, workbook, *, key, type="secondary"):
    if not st.button(label, key=key, type=type):
        return
    try:
        payload = workbook.deliver()
    except ValueError as exc:
        st.warning(str(exc))
        return
    except (sqlite3.Error, OSError) as exc:
        failure(logging.ERROR, "excel.descarga_auditoria", exc)
        st.warning("No se pudo registrar la descarga. Vuelve a pulsar Descargar Excel en un momento.")
        return
    _browser_excel(data={"xlsx": b64encode(payload).decode("ascii"), "name": workbook.filename,
                         "transfer": uuid4().hex}, key=f"navegador-{key}", height=1)

from store import event


def proposal_panel(db,entries,page_id):
    shown=[e for e in entries if e['row']['page_id']==page_id]
    if not shown:return
    first=shown[0]['data']
    summary = operational_summary(first)
    st.caption(f"Emisor · {summary['Emisor']} | Destinatario · {summary['Destinatario']}")
    location_fields = ("Punto de emisión", "Destino documental")
    if any(summary[field] for field in location_fields):
        st.caption(" | ".join(f"{field} · {summary[field]}" for field in location_fields if summary[field]))
    if first.get("route_review_reason") and any("patio" in entry["alerts"] for entry in shown):
        st.warning(first["route_review_reason"])
    with st.expander("Lecturas y trazabilidad"):
        for label in ("Origen detectado", "Origen operacional", "Destino propuesto", "Finalidad del movimiento"):
            st.caption(f"{label} · {summary[label]}")
        if first.get("issuer_tax_office_raw"):
            st.caption("Oficina tributaria · " + first["issuer_tax_office_raw"])
        if first.get("emission_place_raw") and first["emission_place_raw"] != summary["Punto de emisión"]:
            st.caption("Lectura inicial del punto de emisión · " + first["emission_place_raw"])
        if first.get("header_confirmed_by"):
            st.caption("Encabezado confirmado por " + first["header_confirmed_by"])
        for entry in shown:
            data = entry["data"]
            events = [dict(row) for row in db.execute(
                "select * from audit where record_id=? order by id desc", (entry["row"]["id"],))]
            amount = operational_summary(data, events).get("Cantidad verificada")
            if amount:
                st.caption(f"Cantidad verificada · {amount} · {data.get('desc') or ''}")
            if entry["state"] == "Aprobado":
                st.caption("Aprobado · " + (data.get("desc") or "Movimiento"))
            elif data.get("category_confirmed_by"):
                st.caption(f"Categoría cotejada · {data.get('category')} · {data['category_confirmed_by']}")

def duplicate_panel(db,lot,group,actor):
    candidates={e['row']['id']:e for e in group['entries'] if 'duplicados' in e['alerts']}
    if len(candidates)<2:return
    with st.expander('Resolver posible duplicado',expanded=True):
        st.warning('Pendiente de revisión documental. Esta decisión no aprueba movimientos.')
        ids=sorted(candidates)
        token=f'{lot}-{ids}-{[candidates[i]["row"]["version"] for i in ids]}'
        def label(i):
            e=candidates[i];return f"Registro {i} · {e['row']['source']} · página {e['row']['number']} · {e['data'].get('desc')}"
        with st.form('duplicate-decision-'+token):
            decision=st.selectbox('Decisión sobre el duplicado',['Necesito verificar','Es otra copia del mismo movimiento','Son movimientos distintos'])
            keep=st.selectbox('Registro que se conserva',ids,format_func=label)
            other=st.selectbox('Otro registro',ids,index=1,format_func=label)
            reason=st.text_area('Documento, página y motivo de la decisión',help='Identifica el respaldo y qué ocurrió realmente. Ok o Listo no son evidencia suficiente.')
            st.caption('Misma copia: se conserva el primero y se excluye solo el otro pendiente. Distintos: se conservan ambos para revisión individual; no se aprueban. Las fechas contradictorias se resuelven por separado.')
            checked=st.checkbox('Confirmo el efecto de esta decisión sobre los dos registros')
            save=st.form_submit_button('Registrar decisión documental',disabled=not actor)
        if save:
            try:
                resolve_duplicate(db,lot,{i:candidates[i]['row']['version'] for i in (keep,other)},actor,decision,keep,other,reason,confirmed=checked)
                st.session_state['operator-notice']='Decisión documental registrada. Ningún movimiento fue aprobado.'
                st.rerun()
            except (ValueError,sqlite3.Error) as exc:
                st.error(str(exc))

def open_case(lot,key):
    st.session_state[f'guide-focus-{lot}']=key
    st.session_state[f'review-mode-{lot}']='Guía'

def alert_center(db,lot,snapshot,actor,mode,category_column):
    types={'Categoría':{'categoría'},'Fecha':{'fecha'},'Ubicación':{'patio','transportista'},'Cantidad/unidad':{'cantidad','unidad'},'Duplicados':{'duplicados'}}
    selected=[e for e in snapshot['entries'].values() if e['row']['status']=='Pendiente' and set(e['alerts'])&types[mode]]
    st.subheader(mode+' · '+str(len(selected))+' movimientos')
    if not selected:
        st.success('No quedan alertas de este tipo.');return
    if mode=='Categoría':
        rows=[{'Fila':e['row']['id'],'GD':e['data'].get('gd'),'Material':e['data'].get('desc'),'Categoría':e['data'].get('category'),'Archivo':e['row']['source'],'Página':e['row']['number']} for e in selected]
        revision=tuple((e['row']['id'],e['row']['version']) for e in selected)
        edited=st.data_editor(pd.DataFrame(rows),key=f'bulk-categories-{lot}-{revision}',hide_index=True,width='stretch',disabled=['Fila','GD','Material','Archivo','Página'],column_config={'Categoría':category_column()})
        changes={int(r['Fila']):r['Categoría'] for r in edited.to_dict('records') if r['Categoría']!=next(e['data'].get('category') for e in selected if e['row']['id']==r['Fila'])}
        st.caption(f'{len(changes)} cambios de categoría. No confirma fechas, cantidades, unidades ni destinos de otras guías.')
        checked=st.checkbox('Confirmo las categorías seleccionadas antes de guardar',key=f'bulk-confirm-{lot}-{revision}-{tuple(changes.items())}')
        if st.button('Guardar categorías seleccionadas',disabled=not (actor and changes and checked)):
            try:
                expected={e['row']['id']:e['row']['version'] for e in selected if e['row']['id'] in changes}
                ids=save_categories(db,lot,expected,changes,actor,confirmed=checked)
                st.session_state['operator-notice']=f'Se guardaron {len(ids)} categorías. Revisa las alertas que aún correspondan; no se aprobaron movimientos.'
                st.rerun()
            except ValueError as exc:st.error(str(exc))
    else:
        st.dataframe([{'GD':e['data'].get('gd'),'Material':e['data'].get('desc'),'Qué falta':' · '.join(e['alerts'].values()),'Archivo':e['row']['source'],'Página':e['row']['number']} for e in selected],hide_index=True,width='stretch')
        st.info('La evidencia de fecha, ubicación, cantidad/unidad y duplicados debe cotejarse por guía. No se extiende una decisión a documentos distintos.')
    cases=[k for k,g in snapshot['groups'].items() if any(e in selected for e in g['entries'])]
    key=st.selectbox('Abrir una guía para cotejar',cases,format_func=lambda k:'GD '+str(k[1]))
    st.button('Ver documento y resolver',on_click=open_case,args=(lot,key))

def _active_download(key, lot, actor):
    current = st.session_state.get(key)
    if current and (current.lot != lot or current.actor != actor
                    or getattr(current.actor, "patio", None) != getattr(actor, "patio", None)
                    or current.expired()):
        st.session_state.pop(key, None)
        return None
    return current


def archived_download(db, lot, emission, actor):
    key = "descarga-archivada"
    current = _active_download(key, lot, actor)
    if not current or current.emission != emission:
        try:
            current = st.session_state[key] = prepare_archived(db, lot, emission, actor)
        except ValueError as exc:
            st.warning(str(exc))
            return
        except (sqlite3.Error, OSError) as exc:
            failure(logging.ERROR, "excel.preparar_archivado", exc)
            st.warning("No se pudo preparar el Excel archivado. Vuelve a intentarlo.")
            return
    excel_button("Descargar archivo emitido", current, key=f"excel-archivo-{emission}")


def review_download(db, lot, approved, actor, *, pending=0, documents_pending=0):
    key = "descarga-revision"
    current = _active_download(key, lot, actor)
    partial = bool(pending or documents_pending or (current and current.partial))
    if partial:
        st.warning("Exportación parcial · Revisa los movimientos pendientes y la cobertura del lote.")
    if pending:
        st.info(f"Movimientos pendientes en el lote · {pending}. Solo se descargan aprobados con cantidad válida.")
    if documents_pending:
        st.info("El lote tiene cobertura documental incompleta.")
    if not actor:
        st.info("Indica tu Nombre y Patio para registrar la descarga.")
        return
    if st.session_state.get("work-tab") != "Descargar Excel":
        return
    if not approved and not current:
        st.info("Aprueba los movimientos verificados para habilitar la descarga.")
        return
    if current and st.button("Actualizar Excel", key="actualizar-excel"):
        st.session_state.pop(key, None)
        current = None
    if not current:
        try:
            current = st.session_state[key] = prepare_review(db, lot, actor)
        except ValueError as exc:
            st.info(str(exc))
            return
        except (sqlite3.Error, OSError, TypeError, RuntimeError) as exc:
            failure(logging.ERROR, "excel.preparar_revision", exc)
            st.warning("No se pudo preparar el Excel del lote. Vuelve a intentarlo.")
            return
    if current.excluded:
        st.warning(f"Excel parcial · {current.excluded} aprobados sin cantidad válida quedaron fuera.")
    count = len(current.records)
    noun = "movimiento" if count == 1 else "movimientos"
    st.caption("El Excel preparado se mantiene fijo. Actualízalo para incluir cambios posteriores.")
    excel_button(f'Descargar Excel{" parcial" if current.partial else ""} ({count} {noun})',
                 current, type="primary", key=f"excel-revision-{current.event}")
