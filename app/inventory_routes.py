"""Documentary route classification and approved local inventory effects."""
import math
import re

from center_catalog import active_catalog
from observation_routes import pending_route
from rules import PATIOS, movement_type, named_external, normalized, outside_scope

DIRECT = "Directo externo"
NO_PATIO = "Sin patio documental"
NON_INVENTORY_CLASSES = frozenset({DIRECT, NO_PATIO})
UNKNOWN = "Indeterminado"
OUTSIDE_INVENTORY = "Sin efecto de inventario"
LABELS = {"Entrada": "Entrada al patio", "Salida": "Salida desde el patio",
          "Traslado": "Traslado entre patios", DIRECT: "Directo externo",
          NO_PATIO: "Sin participación documental de patio", UNKNOWN: "Indeterminado"}


def documentary_route_issue(data):
    origin, dest = data.get("origin"), data.get("dest")
    if data.get("excluded") or outside_scope(origin, dest):
        return "Base Melinka queda fuera del proyecto"
    if pending_route(data):
        return data["route_observation"]["reason"]
    resolution = data.get("route_conflict_resolution") or {}
    if data.get("documentary_route_conflict") and not (
        resolution.get("actor") and resolution.get("reason")
        and resolution.get("origin") == origin and resolution.get("dest") == dest
    ):
        return data.get("route_review_reason") or "Resuelve los destinos documentales contradictorios."
    route = data.get("route_observation") or {}
    if (data.get("route_header_issues") and route.get("state") != "propuesta"
            and data.get("operational_route_source") != "manual"):
        return " ".join(data["route_header_issues"].values())
    if ((data.get("destination_conflict") or data.get("recipient_conflict") or data.get("origin_observation_conflict"))
            and data.get("operational_route_source") != "manual" and route.get("state") != "propuesta"):
        return "Coteja las ubicaciones contradictorias con la guía."
    for name in (origin, dest):
        if name in PATIOS:
            continue
        key = normalized(name)
        if (len(key) < 3 or not re.search(r"[a-z]", key)
                or re.match(r"^(?:patio\b|sin lectura\b|ilegible\b|desconocido\b|por confirmar\b)", key)
                or key in {"centro", "proveedor", "vertedero", "ruta", "lote", "sii"}):
            return "Coteja el origen y el destino con la guía."
    if normalized(origin) == normalized(dest):
        return "Origen y destino deben ser distintos."
    return None


def assess_movement(data, catalog=None):
    """Keep the printed route. A habitual patio is reference evidence only."""
    origin, dest = data.get("origin"), data.get("dest")
    issue = documentary_route_issue(data)
    direction = movement_type(origin, dest, data.get("recycling_provider"))
    route = data.get("route_observation") or {}
    source = ("Revisión manual" if data.get("operational_route_source") == "manual"
              else route.get("decision_source") if route.get("state") == "propuesta"
              else "Datos documentales y homologaciones")
    references = []
    endpoints = {}
    if catalog is None:
        try:
            catalog = active_catalog()
        except (OSError, ValueError):
            catalog = None
    if catalog:
        for field, name, other in (("origin", origin, dest), ("dest", dest, origin)):
            if name and name not in PATIOS:
                endpoint = catalog.resolve(name, issuer=data.get("issuer"), field=field)
                if endpoint.get("kind") == "centro" and endpoint["method"] in ("exacta", "alias cotejado"):
                    endpoints[field] = endpoint
                    habitual = catalog.habitual(endpoint["id"])
                    references.append({"extremo": field, "centro_id": endpoint["id"],
                                       "centro": endpoint["name"], **habitual,
                                       "difiere": other in PATIOS and habitual["estado"] == "confirmada"
                                                   and habitual["patio"] != other})
    kind = UNKNOWN
    if not issue and direction:
        kind = "Salida" if direction == "Salida por reciclaje" else direction
    elif not issue:
        evidence = route.get("final", {}).get("endpoints", {})
        origin_raw = data.get("origin_document") or data.get("origin_raw")
        dest_raw = data.get("destination_document") or data.get("dest_raw")
        manual = data.get("operational_route_source") == "manual"
        origin_named = named_external(origin) or "origin" in endpoints or bool(evidence.get("origin"))
        dest_named = (named_external(dest) or "dest" in endpoints or bool(evidence.get("dest"))
                      or bool(data.get("recycling_provider") and normalized(dest) == normalized(data["recycling_provider"]))
                      or bool(data.get("recipient_legal_name") and normalized(dest) == normalized(data["recipient_legal_name"])))
        header = data.get("route_header_evidence", {})
        documented = all(
            normalized(raw) == normalized(data[field]) or any(
                endpoint.get("name") == data[field] and endpoint["method"] in ("exacta", "alias cotejado")
                for endpoint in header.get(field, ())
            )
            for field, raw in (("origin",origin_raw), ("dest",dest_raw))
        )
        if origin_named and dest_named and (manual or evidence or documented):
            origin_is_center = ("origin" in endpoints or evidence.get("origin", {}).get("kind") == "centro"
                                or bool(re.match(r"^centro\s", normalized(origin))))
            dest_is_center = ("dest" in endpoints or evidence.get("dest", {}).get("kind") == "centro"
                              or bool(re.match(r"^centro\s", normalized(dest))))
            kind = DIRECT if origin_is_center and not dest_is_center else NO_PATIO
        else:
            issue = "Falta evidencia para distinguir un movimiento directo de una ruta con patio."
    return {"clase": kind, "fuente": source, "motivo_revision": issue, "referencias_centros": references}


def inventory_effects(data, movement, status):
    """Compute the signed effects of a single approved row using its positive quantity."""
    amount = data.get("signed")
    if (status != "Aprobado" or movement["clase"] == UNKNOWN or movement["clase"] in NON_INVENTORY_CLASSES
            or type(amount) not in (int, float) or not math.isfinite(amount) or amount <= 0):
        return []
    return [{"patio": patio, "cantidad": amount * sign, "unidad": data.get("unit")}
            for patio, sign in ((data.get("origin"), -1), (data.get("dest"), 1))
            if patio in PATIOS]
