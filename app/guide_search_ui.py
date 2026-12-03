"""Historical folio lookup without entering the active review workflow."""
from datetime import date

import streamlit as st

from document_viewer import document_viewer
from guide_search import load_matched_page, parse_folios, search_guides
from rules import PATIOS


SEARCH_TAB = "Buscar guías"

# Delegate Enter to the existing Streamlit textarea submit, scoped to this form.
_SEARCH_ENTER = """
<script>
(() => {
    const form = document.currentScript?.closest('[data-testid="stForm"]');
    if (!form || form.dataset.guideSearchEnter) return;
    form.dataset.guideSearchEnter = "true";
    form.addEventListener("keydown", event => {
        if (event.target.tagName !== "TEXTAREA" || event.key !== "Enter" || event.isComposing ||
            event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
        event.preventDefault();
        event.stopPropagation();
        if (!event.repeat) {
            event.target.dispatchEvent(new KeyboardEvent("keydown", {
                key: "Enter", ctrlKey: true, bubbles: true, cancelable: true
            }));
        }
    }, true);
})();
</script>
"""



def _format_date(value):
    if not value:
        return ""
    try:
        return date.fromisoformat(value).strftime("%d-%m-%Y")
    except ValueError:
        return value


def _display_rows(results):
    rows = []
    for document, pages in results.items():
        for page, entries in pages.items():
            for data in entries:
                patios = dict.fromkeys(place for place in (data["origin"], data["destination"]) if place in PATIOS)
                rows.append({
                    "GD": document.folio,
                    "Fecha": _format_date(data["date"]),
                    "Archivo": document.source or "",
                    "Página": page.number,
                    "Origen": data["origin"] or "",
                    "Destino": data["destination"] or "",
                    "Material": data["material"] or "",
                    "Cantidad": "" if data["quantity"] is None else str(data["quantity"]),
                    "Unidad": data["unit"] or "",
                    "Estado": data["status"] or "",
                    "Patio": " · ".join(patios),
                    "Lote": document.lot or "",
                    "ID de página": page.id,
                    "ID de movimiento": data["record_id"],
                })
    return rows


def search_panel(db):
    last_text, folios, invalid = st.session_state.get("guide-search-query", ("", (), ()))
    with st.form("guide-history-search"):
        query = st.text_area("Número de guía", value=last_text, key="guide-search-input",
                             placeholder="Ej. 639109 o 639109; 9767 - 535606", height=85, max_chars=5000,
                             help="Para un solo folio, escribe el número. Para varios, usa punto y coma, "
                                  "un guion con espacios a ambos lados o saltos de línea. El prefijo GD es opcional.")
        st.caption("Enter busca. Mayús + Enter añade una línea.")
        submitted = st.form_submit_button("Buscar", type="primary")
        st.html(_SEARCH_ENTER, unsafe_allow_javascript=True)
    if submitted:
        folios, invalid = parse_folios(query)
        st.session_state["guide-search-query"] = (query, folios, invalid)
        st.session_state.pop("guide-search-visible", None)
    if invalid:
        st.warning("Entradas omitidas. Usa solo números y el prefijo opcional GD.")
        st.text(" · ".join(invalid))
    if not folios:
        if submitted and not invalid:
            st.info("Escribe uno o más números de guía.")
        return

    results = search_guides(db, folios)
    found = {document.folio for document in results}
    missing = [folio for folio in folios if folio not in found]
    if missing:
        st.warning("Guías no encontradas · " + ", ".join(missing))
    if not results:
        return
    st.dataframe(_display_rows(results), hide_index=True, width="stretch")

    def label(document):
        ids = [p.id for p in results[document] if p.id is not None]
        page_suffix = f" · ID de página {min(ids)}" if ids else ""
        return (f"GD {document.folio} · {document.source or 'Archivo sin referencia'}"
                f" · Lote {(document.lot or 'sin referencia')[:12]}{page_suffix}")

    stored_document, stored_page = st.session_state.get("guide-search-choice", (None, None))
    documents = tuple(results)
    document = st.selectbox("Coincidencia", documents,
                            index=documents.index(stored_document) if stored_document in results else 0,
                            format_func=label)
    pages = tuple(results[document])
    if len(pages) > 1:
        page = st.selectbox("Página vinculada", pages,
                            index=pages.index(stored_page) if stored_page in pages and stored_document == document else 0,
                            format_func=lambda p: f"Página {p.number or 'sin número'} · ID {p.id or 'sin referencia'}")
    else:
        page = pages[0]
    st.session_state["guide-search-choice"] = (document, page)
    if st.button("Visualizar", type="primary", key="guide-search-open"):
        st.session_state["guide-search-visible"] = document
    if st.session_state.get("guide-search-visible") != document:
        return

    try:
        image = load_matched_page(db, document, page)
    except ValueError as exc:
        st.warning(str(exc))
        return
    if not image:
        st.info("La guía está registrada. Esta página no tiene una imagen guardada.")
        return
    st.caption(f"GD {document.folio} · {document.source} · página {page.number}")
    document_viewer(image, key=f"search-document-{document.lot}-{page.id}-{document.folio}")
