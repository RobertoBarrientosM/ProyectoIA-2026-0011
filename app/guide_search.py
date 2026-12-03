"""Read-only metadata and exact documentary page selection for processed guides."""
from dataclasses import dataclass
import json
import re
import sqlite3

from local_data import local_database


_FOLIO = re.compile(r"(?:GD[ \t]*)?([0-9]+)", re.IGNORECASE | re.ASCII)
_PAGE_NOTE = re.compile(r"\bGD leída:\s*([0-9]+)(?![0-9A-Za-z])")


def normalize_folio(value):
    if value is None:
        return None
    match = _FOLIO.fullmatch(str(value).strip())
    return match[1] if match else None


def parse_folios(text):
    found, invalid = {}, {}
    for term in re.split(r"[;\r\n]+|(?<= )-(?= )", text):
        clean = term.strip()
        if not clean:
            continue
        folio = normalize_folio(clean)
        if folio is None:
            invalid[clean] = None
        else:
            found[folio] = None
    return tuple(found), tuple(invalid)


def _noted_folio(note):
    match = _PAGE_NOTE.search(note or "")
    return match[1] if match else None


def connect_search(path):
    path = local_database(path)
    db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=20)
    db.row_factory = sqlite3.Row
    db.create_function("search_folio", 1, normalize_folio, deterministic=True)
    db.create_function("noted_folio", 1, _noted_folio, deterministic=True)
    return db


@dataclass(frozen=True)
class DocumentMatch:
    folio: str
    lot: str | None
    source: str | None
    digest: str | None


@dataclass(frozen=True)
class MatchedPage:
    id: int | None
    number: int | None


_RECORD_FOLIO = "CASE WHEN json_valid(r.data) THEN search_folio(json_extract(r.data,'$.gd')) END"

# Return rows and document references even when the page record is missing. The BLOB is
# deliberately absent from this query. Page notes can identify guides with zero movements.
_SEARCH_SQL = f"""
WITH requested AS (SELECT key AS position, value AS folio FROM json_each(?))
SELECT q.position, q.folio, p.lot, p.source, p.digest, r.page_id, p.number,
       r.id AS record_id, r.status,
       json_extract(r.data,'$.date') AS date, json_extract(r.data,'$.origin') AS origin,
       json_extract(r.data,'$.dest') AS destination, json_extract(r.data,'$.desc') AS material,
       json_extract(r.data,'$.signed') AS quantity, json_extract(r.data,'$.unit') AS unit
FROM records r
JOIN requested q ON q.folio={_RECORD_FOLIO}
LEFT JOIN pages p ON p.id=r.page_id
UNION ALL
SELECT q.position, q.folio, p.lot, p.source, p.digest, p.id, p.number,
       NULL, 'Sin movimientos registrados', NULL, NULL, NULL, NULL, NULL, NULL
FROM pages p
JOIN requested q ON q.folio=noted_folio(p.note)
UNION ALL
SELECT q.position, q.folio, e.lot, e.source,
       CASE WHEN p.lot=e.lot AND p.source=e.source AND p.number IS e.number THEN p.digest END,
       e.page_id, e.number, NULL,
       CASE WHEN e.resolved_at IS NULL THEN 'Incidencia pendiente' ELSE 'Incidencia resuelta' END,
       NULL, NULL, NULL, NULL, NULL, NULL
FROM document_exceptions e
JOIN requested q ON q.folio=search_folio(e.gd)
LEFT JOIN pages p ON p.id=e.page_id
ORDER BY position, lot, source, number, record_id
"""


def search_guides(db, folios):
    """Group exact hits by file and lot, keeping all recorded material rows on each page."""
    results = {}
    for row in db.execute(_SEARCH_SQL, (json.dumps(folios),)):
        document = DocumentMatch(row["folio"], row["lot"], row["source"], row["digest"])
        page = MatchedPage(row["page_id"], row["number"])
        matches = results.setdefault(document, {}).setdefault(page, [])
        if row["record_id"] is not None:
            if matches and matches[0]["record_id"] is None:
                matches.clear()
            matches.append(row)
        elif not matches or (matches[0]["record_id"] is None and row["status"].startswith("Incidencia")):
            matches[:] = [row]
    return results


def load_matched_page(db, document, page):
    """Validate the persisted attachment and folio under one SQLite read snapshot."""
    invalid_link = "La página guardada no se puede vincular de forma inequívoca con esta guía."
    if page.id is None or page.number is None or not document.lot or not document.source:
        raise ValueError(invalid_link)
    with db:
        db.execute("BEGIN")
        binding = (page.id, document.lot, document.source, page.number, document.digest)
        where = "id=? AND lot=? AND source=? AND number=? AND digest IS ?"
        metadata = db.execute(f"SELECT note FROM pages WHERE {where}", binding).fetchone()
        if metadata is None:
            raise ValueError(invalid_link)
        stated = set(_PAGE_NOTE.findall(metadata["note"] or ""))
        if not stated:
            stated = {row[0] for row in db.execute(
                f"SELECT {_RECORD_FOLIO} FROM records r WHERE r.page_id=? "
                "UNION SELECT search_folio(gd) FROM document_exceptions "
                "WHERE page_id=? AND lot=? AND source=? AND number=?",
                (page.id, page.id, document.lot, document.source, page.number),
            ) if row[0] is not None}
        if stated != {document.folio}:
            raise ValueError(invalid_link)
        return db.execute(f"SELECT image FROM pages WHERE {where}", binding).fetchone()[0]
