"""Declared operator context and documentary history filtering."""
from rules import PATIO_CARDONAL, PATIO_ALVAREZ, PATIO_LAVOZ

PATIO_LABELS = {"Cardonal": PATIO_CARDONAL, "Álvarez": PATIO_ALVAREZ, "Lavoz": PATIO_LAVOZ}
ALL_LOTS = "Todos los lotes"
NO_PATIO = "Sin patio en la ruta"


class DeclaredName(str):
    """A display name carrying session context for audit, never a credential."""

    def __new__(cls, name, patio):
        name = name.strip()
        if not name or patio not in PATIO_LABELS:
            raise ValueError("Indica tu Nombre y elige un Patio.")
        instance = super().__new__(cls, name)
        instance.patio = patio
        return instance

    def __getnewargs__(self):
        return str(self), self.patio


def lots_for_patio(db, scope):
    lots = list(db.execute("SELECT id,name FROM lots ORDER BY rowid DESC"))
    if scope == ALL_LOTS:
        return {row["id"]: row["name"] for row in lots}
    patio = PATIO_LABELS.get(scope)
    if patio:
        matching = db.execute(
            "SELECT DISTINCT p.lot FROM pages p JOIN records r ON r.page_id=p.id "
            "WHERE r.status!='Eliminado' AND (json_extract(r.data,'$.origin')=? "
            "OR json_extract(r.data,'$.dest')=?)", (patio, patio)
        )
    else:
        matching = db.execute(
            "SELECT id FROM lots WHERE NOT EXISTS (SELECT 1 FROM pages p JOIN records r ON r.page_id=p.id "
            "WHERE p.lot=lots.id AND r.status!='Eliminado' AND "
            "(json_extract(r.data,'$.origin') IN (?,?,?) OR json_extract(r.data,'$.dest') IN (?,?,?)))",
            tuple(PATIO_LABELS.values()) * 2,
        )
    ids = {row[0] for row in matching}
    return {row["id"]: row["name"] for row in lots if row["id"] in ids}
