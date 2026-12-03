"""Operational eligibility for exception review, independent of Streamlit and SQLite."""
from perfil import ISSUER, SETTINGS
import math
import re
from datetime import date

from catalog import material_key
from review_confirmation import manual_emission_required
from inventory_routes import UNKNOWN, assess_movement
from material_categories import classify_material
from rules import (PATIO_ALVAREZ, assess_ocr_quantity, dispatch_location, documentary_material, duplicate_evidence, legacy_quantity_issue, legacy_material_rule, location,
                   material_rule, movement_type, normalize_unit, normalized, outside_scope,
                   parse_quantity, verified_quantity_from_crops)

READY = "Listo para aprobar"
REVIEW = "Requiere revisión"
DOCUMENT = "Guía incompleta o sin materiales detectados"
CONFIRMED_ORIGINS = SETTINGS["origenes_confirmados"]


def pending_material_data(data):
    """Offer normalization of an original OCR reading when its product code is known."""
    if data.get("desc_source") == "Manual" or data.get("desc_normalizacion"):
        return data
    original = data.get("desc_documental") or data.get("desc_crop") or data.get("desc_raw")
    if not original or original != data.get("desc"):
        return data
    desc, evidence = documentary_material(original, code=data.get("code") or data.get("code_crop"))
    if evidence is None:
        return data
    return data | {"desc": desc, "desc_documental": original, "desc_normalizacion": evidence}


def operational_data(data):
    """Apply verified rules to current data while preserving original readings."""
    data = pending_material_data(data)
    if data.get("route_observation") or data.get("operational_route_source") == "manual":
        return data
    origin = dispatch_location(data.get("origin"), data.get("issuer"), "origin")
    destination = dispatch_location(data.get("dest"), data.get("issuer"), "dest")
    if (origin, destination) != (data.get("origin"), data.get("dest")) and not data.get("excluded"):
        data = data | {
            "origin_raw": data.get("origin_raw", data.get("origin")),
            "dest_raw": data.get("dest_raw", data.get("dest")),
            "origin": origin, "dest": destination,
            "direction": movement_type(origin, destination, data.get("recycling_provider")),
        }
    if "operational_origin" in data or "operational_destination" in data:
        data = data | {"operational_origin": data.get("origin"), "operational_destination": data.get("dest")}
    if data.get("operational_confirmation"):
        return data
    folio = str(data.get("gd") or "").strip().lstrip("0")
    origin = data.get("origin_raw") or data.get("origin")
    destination = data.get("dest")
    if (normalized(origin) not in CONFIRMED_ORIGINS.get(folio, ())
            or (normalized(origin) == "centro ayu 4" and data.get("issuer") != ISSUER)
            or data.get("issuer") not in (None, "", ISSUER)
            or data.get("excluded") or data.get("recycling_provider")
            or outside_scope(origin, destination, data.get("shipping_dest_raw"))
            or normalized(destination) not in {"", "ruta", "lote", "patio alvarez"}):
        return data
    return data | {
        "origin_raw": origin, "dest_raw": data.get("dest_raw", destination),
        "origin": "Centro Aysén 4", "dest": PATIO_ALVAREZ, "direction": "Entrada",
        "operational_origin": "Centro Aysén 4", "operational_destination": PATIO_ALVAREZ,
        "operational_confirmation": f"Validación operacional AquaChile · GD {folio}",
    }


def positive(amount):
    return type(amount) in (int, float) and math.isfinite(amount) and amount > 0


def quantity_issue(data):
    if data.get("qty_confirmed_at"):
        return None
    first, second = data.get("qty"), data.get("qty_crop")
    evidence = data.get("quantity_evidence") or {}
    recovered = verified_quantity_from_crops(first, evidence.get("readings", ()))
    if recovered is not None and positive(data.get("signed")) and recovered == parse_quantity(data["signed"]):
        return None
    issue = legacy_quantity_issue(data) or (assess_ocr_quantity(first)[1] if first else None)
    if issue:
        return issue
    if first and second:
        try:
            if parse_quantity(first) == parse_quantity(second):
                return None
        except ValueError:
            pass
        return "La cantidad inicial y la relectura no coinciden"
    return None


def unit_issue(data, expected):
    unit = normalize_unit(data.get("unit"))
    if not unit:
        return "Unidad ausente o sin una regla válida"
    if data.get("unit_confirmed_at"):
        return None
    initial = normalize_unit(data.get("unit_raw"))
    second = normalize_unit(data.get("unit_crop"))
    if (initial and initial != unit) or (second and second != unit):
        return "La unidad documental y la unidad operacional no coinciden"
    if expected and expected != unit:
        return f"La unidad difiere de la regla {expected}"
    if data.get("unit_source") == "Inferida" and expected != unit:
        return "La unidad inferida necesita una regla vigente"
    return None


def structure_issue(data):
    if data.get("structure_confirmed_at"):
        return None
    if data.get("ocr_source") == "RapidOCR":
        return "Coteja la descripción, cantidad y unidad recuperadas por el OCR de rescate"
    issues = data.get("ocr_issues", data.get("issues")) or ()
    if any("Código no confirmado" in issue or "Código no recuperado" in issue
           or "estructura incompleta" in issue.lower() for issue in issues):
        return "Coteja la identificación y la fila del material en el escaneo"
    return None


def valid_folio(value):
    return bool(re.fullmatch(r"[0-9]{3,12}", str(value or "").strip())
                and str(value).strip().lstrip("0"))


RESIDUAL_CONFIRMATION_SOURCE = "Cotejo manual de Otros"
RESIDUAL_CONFIRMATION_ALERT = "Confirma la categoría Otros tras cotejar el material en la guía."


def residual_catalog_match(data, *, structure_confirmed=False, quantity_confirmed=False):
    identified = (structure_confirmed or data.get("structure_confirmed_at") or
                  (data.get("code") and data.get("unit_source") == "Leída" and not structure_issue(data)))
    return classify_material(data.get("desc"), identified_row=bool(
        identified and normalize_unit(data.get("unit")) and positive(data.get("signed"))
        and (quantity_confirmed or not quantity_issue(data))))["category"] == "Otros"


def residual_confirmation_needed(data):
    if data.get("category") != "Otros":
        return False
    if (data.get("category_source") == RESIDUAL_CONFIRMATION_SOURCE
            and data.get("category_confirmed_at") and data.get("category_confirmed_by")):
        return False
    return not residual_catalog_match(data)


def can_confirm_residual_material(description):
    text = normalized(description)
    if (not re.search(r"[a-z]", text)
            or re.fullmatch(r"(?:otros?|material(?:es)?|pieza(?:s)?|insumo(?:s)?|repuestos?|s i|n a)", text)
            or re.search(r"\b(?:ilegible|desconocid[oa]s?|sin (?:identificar|lectura|equivalencia)|no identificad[oa]s?)\b", text)):
        return False
    classification = classify_material(description, identified_row=True)
    return classification["category"] == "Otros" or classification["category_status"] == "desconocido"


def blocking_alerts(data, *, incomplete=False, unit_catalog=None, movement=None, check_residual=True):
    alerts = {}
    if incomplete:
        alerts["documento"] = DOCUMENT
    elif not valid_folio(data.get("gd")):
        alerts["documento"] = "Folio ausente o dudoso"
    elif not data.get("desc"):
        alerts["documento"] = "Material sin identificar"
    elif structure_issue(data):
        alerts["documento"] = structure_issue(data)
    elif data.get("material_review_pending"):
        alerts["documento"] = "Marca Cotejado para confirmar el material corregido."
    elif data.get("requires_individual_review"):
        alerts["documento"] = "El movimiento se reabrió y requiere una nueva aprobación individual"
    try:
        date.fromisoformat(data.get("date") or "")
    except (ValueError, TypeError):
        alerts["fecha"] = ("Completa y coteja la fecha de emisión de la guía."
                            if manual_emission_required(data) else "Fecha ausente o inválida")
    else:
        if manual_emission_required(data):
            alerts["fecha"] = "Coteja la fecha de emisión con la página de esta guía."
    if quantity_issue(data):
        alerts["cantidad"] = quantity_issue(data)
    elif not positive(data.get("signed")):
        alerts["cantidad"] = "Ingresa una cantidad numérica mayor que cero"
    # Existing approvals keep the policy under which they were reviewed. New
    # classifications carry their own decision and catalog version in the record.
    recommended_category, expected = legacy_material_rule(data.get("desc"))
    catalog_unit = (unit_catalog or {}).get(material_key(data.get("desc")))
    if catalog_unit and normalize_unit(catalog_unit) != normalize_unit(data.get("unit")):
        alerts["unidad"] = f"Confirma la unidad {catalog_unit} del catálogo de material"
    elif unit_issue(data, expected):
        alerts["unidad"] = unit_issue(data, expected)
    origin, destination = data.get("origin"), data.get("dest")
    direction = movement_type(origin, destination, data.get("recycling_provider"))
    movement = movement if movement is not None else assess_movement(data)
    if movement["clase"] == UNKNOWN:
        alerts["patio"] = movement["motivo_revision"]
    elif origin != location(origin) or destination != location(destination):
        alerts["patio"] = "Guarda las ubicaciones con sus nombres operacionales"
    elif data.get("direction") != direction:
        alerts["patio"] = "El tipo de movimiento no coincide con sus ubicaciones"
    category = data.get("category")
    unclassified_checked = (data.get("category_status") == "sin_equivalencia_confirmada"
                            and category == "Por clasificar" and data.get("category_confirmed_at")
                            and data.get("category_confirmed_by") and not data.get("category_required"))
    if check_residual and residual_confirmation_needed(data):
        alerts["categoría"] = RESIDUAL_CONFIRMATION_ALERT
    elif data.get("catalog_version") and data.get("category_status") in {"ambiguo", "desconocido"}:
        alerts["categoría"] = data.get("category_reason") or "Confirma la familia del material"
    elif not unclassified_checked and (data.get("category_required") or data.get("catalog_version") or recommended_category != "Por clasificar") and category in (None, "", "Por clasificar"):
        alerts["categoría"] = "Completa la categoría aprobada del material"
    return alerts


def source_line(row, data):
    item = data.get("i")
    if row["digest"] and type(item) is int and item > 0:
        return row["digest"], row["number"], item
    return None


def duplicate_candidate(row, data, other, candidate):
    if row["id"] == other["id"]:
        return None
    if row["page_id"] == other["page_id"]:
        first, second = data.get("i"), candidate.get("i")
        if first is not None and second is not None and first != second:
            return None
    evidence = duplicate_evidence(row, data, other, candidate)
    line = source_line(row, data)
    same_line = line is not None and line == source_line(other, candidate)
    if same_line and not evidence:
        evidence = {"ID": other["id"], "Archivo": other["source"], "Página": other["number"],
                    "Folio": "Difiere o no está disponible", "Documento SHA-256": "Misma página"}
    elif not evidence or (evidence["Material"] == "Difiere" and not same_line):
        return None
    if same_line:
        evidence["Evaluación"] = "Misma línea del documento original"
    for title, key in (("Origen", "origin"), ("Destino", "dest")):
        first, second = normalized(location(data.get(key))), normalized(location(candidate.get(key)))
        evidence[title] = ("Coincide" if first == second else "Difiere") if first and second else "Sin evidencia"
    same_document = evidence["Documento SHA-256"] != "Archivo distinto"
    if not same_document and any(evidence[key] == "Difiere" for key in ("Emisor (RUT)", "Fecha", "Origen", "Destino")):
        return None
    if not same_document and evidence["Cantidad"] == "Difiere":
        return None
    return evidence
