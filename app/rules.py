"""Operational number interpretation and duplicate evidence, independent of OCR and SQLite."""
from perfil import ISSUER
import json
import re
import unicodedata
from decimal import Decimal
from difflib import SequenceMatcher
from pathlib import Path

PLAIN = re.compile(r"[+-]?[0-9]+(?:[.,][0-9]+)?")
CHILEAN = re.compile(r"[+-]?[0-9]{1,3}(?:\.[0-9]{3})+(?:,[0-9]+)?")


def parse_quantity(value):
    """Accept Chilean grouping and dot decimals outside the grouping pattern."""
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    text = str(value).strip()
    if CHILEAN.fullmatch(text):
        return Decimal(text.replace(".", "").replace(",", "."))
    if PLAIN.fullmatch(text):
        return Decimal(text.replace(",", "."))
    raise ValueError("Cantidad inválida. Usa, por ejemplo, -800, 4,00 o 1.234,50.")


def assess_ocr_quantity(raw, *, single_token=True):
    """Return a numeric interpretation and a reason to withhold it, if applicable."""
    if not raw or not single_token:
        return None, "Cantidad ausente o separada en varios fragmentos"
    try:
        number = parse_quantity(raw)
    except ValueError:
        return None, "Cantidad ilegible o formato ambiguo"
    if number <= 0:
        return number, "Cantidad del documento debe ser positiva"
    if re.fullmatch(r"[0-9]+00", raw):
        return number, "Entero terminado en 00: el OCR pudo omitir el separador decimal"
    if CHILEAN.fullmatch(raw) and "," not in raw and raw.count(".") == 1:
        return number, "Punto con tres cifras: confirmar si separa miles o decimales"
    return number, None


def legacy_quantity_issue(data):
    """Apply the new review rule without rewriting v0.1 records."""
    if "qty" not in data:
        return None
    if "qty_issue" in data:
        return data["qty_issue"]
    return assess_ocr_quantity(data["qty"])[1]


def normalized(value):
    if value is None:
        return ""
    plain = unicodedata.normalize("NFKD", str(value).casefold())
    plain = "".join(c for c in plain if not unicodedata.combining(c))
    return " ".join(re.findall(r"[^\W_]+", plain))


PATIO_CARDONAL = "Patio Cardonal"
PATIO_ALVAREZ = "Patio Álvarez"
PATIO_LAVOZ = "Patio Lavoz"
PATIOS = {PATIO_CARDONAL, PATIO_ALVAREZ, PATIO_LAVOZ}
ALIASES = {
    "patio cardonal": PATIO_CARDONAL,
    "patio cardonal puerto montt": PATIO_CARDONAL,
    "patio cardonal puerto montt puerto montt": PATIO_CARDONAL,
    "patio cardonal pto montt": PATIO_CARDONAL,
    "patio alvarez": PATIO_ALVAREZ,
    "patio rio alvarez": PATIO_ALVAREZ,
    "rio alvarez": PATIO_ALVAREZ,
    "bodega aysen": PATIO_ALVAREZ,
    "bodega aquachile en aysen": PATIO_ALVAREZ,
    "bodega aquachile ubicada en aysen": PATIO_ALVAREZ,
    "bodega aquachile puerto aysen": PATIO_ALVAREZ,
    "patio lavoz": PATIO_LAVOZ,
    "patio la voz": PATIO_LAVOZ,
    "patio de cisnes": PATIO_LAVOZ,
    "patio lavoz cisnes": PATIO_LAVOZ,
    "patio lavoz puerto cisnes": PATIO_LAVOZ,
}
UNITS = {
    "un": "UN", "und": "UN", "uni": "UN", "unidad": "UN", "unidades": "UN",
    "kg": "KG", "kgs": "KG", "m": "M", "mt": "M", "mts": "M",
    "m2": "M2", "m 2": "M2", "m3": "M³", "m 3": "M³",
    "l": "L", "lt": "L", "lts": "L", "litros": "L",
    "ton": "TON", "par": "PAR", "cj": "CJ", "gl": "GL", "pza": "PZA",
}


def normalize_unit(value):
    return UNITS.get(normalized(value))


def location(value):
    return ALIASES.get(normalized(value), value)


def review_location(value):
    """Exact operational alias for new extractions and explicit review edits."""
    return PATIO_ALVAREZ if normalized(value) == "base aysen" else location(value)


def dispatch_location(value, issuer, field):
    """Homologate exact strings verified in the Los Fiordos dispatch fields."""
    if issuer == ISSUER:
        text = normalized(value)
        if field == "origin" and text in {"patio alvarez rancagua rancagua", "patio alvarez rancagua"}:
            return PATIO_ALVAREZ
        if field == "dest":
            if text == "patio cardonaupto montt puerto montt":
                return PATIO_CARDONAL
            if text in {"puerto cisne patio la voz puerto montt", "puerto cisne patio lavoz puerto montt"}:
                return PATIO_LAVOZ
    return location(value)


def outside_scope(*locations):
    return any(re.search(r"\bbase melinka\b", normalized(value)) for value in locations)


def movement_type(origin, destination, recycling_provider=None):
    origin, destination = location(origin), location(destination)
    if not origin or not destination or normalized(origin) == normalized(destination):
        return None
    if outside_scope(origin, destination):
        return None
    if origin in PATIOS and destination in PATIOS:
        return "Traslado"
    if origin == PATIO_ALVAREZ and recycling_provider and normalized(destination) == normalized(recycling_provider):
        return "Salida por reciclaje"
    if origin in PATIOS:
        return "Salida"
    if destination in PATIOS:
        return "Entrada"
    return None


def named_external(value):
    """Identify a printed endpoint type without treating a fuzzy place as a patio."""
    return bool(re.match(r"^(?:centro|proveedor|vertedero|relleno sanitario|reciclajes?)\s+[a-z][a-z0-9 ]*$",
                         normalized(value)))


def documentary_address(value, address=None):
    text = normalized(value)
    return bool(text and ((address and text == normalized(address))
                          or re.match(r"^(?:calle|avenida|avda|ruta|camino|pasaje|parcela|lote|km|linea)\b", text)))


def external_recipient(recipient, address, issuer=None, tax_id=None):
    name = normalized(recipient)
    # An OCR near-match is not evidence of an external entity. Keep its original
    # spelling and the internal documentary destination; never rename the company.
    possibly_internal = any(SequenceMatcher(None, token, "aquachile").ratio() >= .88
                            for token in name.split())
    return bool(name and re.search(r"[a-z]", name) and location(recipient) not in PATIOS
                and not documentary_address(recipient, address)
                and not possibly_internal
                and not re.search(r"\b(?:aquachile|los fiordos)\b", name)
                and not (issuer and tax_id and issuer == tax_id))


def document_locations(origin, destination, shipping_destination, context, *, issuer=None, folio=None,
                       recipient=None, recipient_address=None, recipient_tax_id=None, recipient_conflict=False,
                       destination_conflict=False):
    """Apply exact aliases and require explicit named and regional documentary evidence."""
    origin_ops = review_location(dispatch_location(origin, issuer, "origin"))
    dest_ops = review_location(dispatch_location(destination, issuer, "dest"))
    normalized_context = normalized(context)
    shipping = review_location(shipping_destination)
    unresolved_patio = any(re.search(r"\bpatio\b", normalized(raw)) and resolved not in PATIOS
                           for raw, resolved in ((destination, dest_ops), (shipping_destination, shipping)))
    unbalanced_name = any(str(recipient or "").count(left) != str(recipient or "").count(right)
                          for left, right in (("(", ")"), ("[", "]")))
    conflict = (recipient_conflict or destination_conflict or unresolved_patio
                or (unbalanced_name and dest_ops not in PATIOS and shipping not in PATIOS)
                or (dest_ops in PATIOS and shipping in PATIOS and dest_ops != shipping)
                or (dest_ops in PATIOS and location(recipient) in PATIOS and dest_ops != location(recipient)))
    if conflict:
        dest_ops = None
    elif dest_ops not in PATIOS and shipping in PATIOS:
        dest_ops = shipping
    if not conflict and dest_ops not in PATIOS and normalized(shipping_destination) == "bodega aquachile":
        if re.search(r"\bbodega aquachile puerto aysen\b", normalized_context):
            dest_ops = PATIO_ALVAREZ
    excluded = outside_scope(origin, destination, shipping_destination)
    martino = re.search(r"\b(?:rec[il]clajes?|reciclaic) martino\b", normalized_context)
    aysen = re.search(r"\b(?:puerto aysen|pto aysen|camino aysen chacabuco)\b", normalized_context)
    provider = None
    named_provider = destination if re.match(r"reciclajes? [a-z]", normalized(destination)) else None
    if martino and not re.search(r"\bmartino\b", normalized(origin)):
        named_provider = "Reciclajes Martino"
    if not excluded and not conflict and dest_ops not in PATIOS and named_provider and aysen:
        provider = named_provider
        # A regional address establishes the recipient, not an intermediate patio.
        dest_ops = provider
    external = external_recipient(recipient, recipient_address, issuer, recipient_tax_id)
    if provider and external:
        matches_provider = normalized(recipient).startswith(normalized(provider)) or (
            provider == "Reciclajes Martino"
            and re.match(r"^(?:r[ea]c[il]clajes?|reciclaic) martino\b", normalized(recipient)))
        if not matches_provider:
            dest_ops = None
    elif not provider and not excluded and not conflict and origin_ops in PATIOS and dest_ops not in PATIOS:
        if external:
            printed_center = re.match(r"^centro\b", normalized(destination)) and named_external(destination)
            different_company = (not printed_center and (named_external(destination) or
                                  re.search(r"\b(?:spa|s a|sa|ltda|eirl)\b$", normalized(destination)))
                                 and normalized(destination) != normalized(recipient))
            dest_ops = None if different_company else (dest_ops if printed_center else recipient)
        elif documentary_address(destination, recipient_address) or (not recipient and not named_external(destination)):
            dest_ops = None
    return origin_ops, dest_ops, provider, excluded


def legacy_material_rule(description, catalog=None):
    if catalog is None:
        from material_categories import load_categories
        catalog = load_categories()["reglas_unidad_legacy"]
    text = normalized(material_text(description))
    material = re.sub(r"^(?:(?:otros|oros|ovos|obos|ottoo|ottos|oroc|otos|otroo|\d+|bultos? de) )+", "", text)
    matches = {(row["categoria"], row["unidad"]) for row in catalog
               if any(f"{material} ".startswith(f"{normalized(alias)} ") for alias in row["variantes"])}
    category, unit = next(iter(matches)) if len(matches) == 1 else ("Por clasificar", None)
    if re.search(r"\b(?:cabos?|cuerdas?|planzas?|basura industrial|residuos?)\b", text):
        unit = None
    return category, unit


def material_rule(description, catalog=None):
    """Classify the family separately from the unchanged approved unit rules."""
    if isinstance(catalog, list):
        return legacy_material_rule(description, catalog)
    from material_categories import classify_material
    category = classify_material(description, catalog=catalog)["category"]
    legacy = catalog["reglas_unidad_legacy"] if catalog is not None else None
    return category, legacy_material_rule(description, legacy)[1]


GENERIC_OTHER_CODES = frozenset({"19999"})
OTHER_LABEL = re.compile(r"^\s*otros(?:\s*:\s*|\s+)(?P<material>\S[\s\S]*?)\s*$", re.IGNORECASE)


def documentary_material(raw, *, code=None, isolated_label=False):
    """Return the material and the evidence when Otros belongs to the document template."""
    match = OTHER_LABEL.fullmatch(raw or "")
    if not match or not re.search(r"[^\W\d_]", match["material"]):
        return raw, None
    if code in GENERIC_OTHER_CODES:
        reason = "Etiqueta asociada al código genérico de la fila"
    elif isolated_label and not code:
        reason = "Etiqueta en una línea propia de la celda de producto"
    else:
        return raw, None
    return match["material"], {"regla": "otros_documental_v081", "evidencia": reason,
                               "codigo": code, "etiqueta_en_linea_propia": isolated_label}


def material_text(raw, *, from_ocr=False):
    if raw is None:
        return None
    raw = raw.strip()
    # OCR can attach one closing bracket from the adjacent table cell.
    name = raw.removesuffix("]").rstrip() if from_ocr else raw
    known_mortality = re.fullmatch(
        r"(?:otros(?:\s*:\s*|\s+))?((?:cono|recept[aá]culo)\s+de\s+mortalidad)", name, flags=re.I
    )
    if known_mortality:
        raw = " ".join(known_mortality[1].split())
    raw = re.sub(r"\b(?:contra\s*pesos?|contrapespos|contrapesoss)\b", "Contrapeso", raw, flags=re.I)
    corrected = re.sub(r"\bclazo(s?)\b", lambda match: "Calzo" + match[1].lower(), raw, flags=re.I)
    return re.sub(r"\bflomdor(es)?\b", lambda match: "Flotador" + (match[1] or "").lower(),
                  corrected, flags=re.I)


def corroborated_quantity(raw, crop):
    """A second clean reading may corroborate numeric lookalikes, still subject to review."""
    if not raw or not re.fullmatch(r"[0-9oOzZ]+[.,][0-9oOzZ]{1,2}", raw):
        return None
    if not re.search(r"[oOzZ]", raw):
        return None
    first, _ = assess_ocr_quantity(raw.translate(str.maketrans("oOzZ", "0022")))
    second, issue = assess_ocr_quantity(crop)
    return second if first == second and not issue else None


def verified_quantity_from_crops(initial, crops):
    """Two aligned, agreeing readings can recover a missing OCR cell."""
    if re.search(r"[\d.,]", str(initial or "")) or len(crops) != 2:
        return None
    values = [assess_ocr_quantity(raw) for raw in crops if isinstance(raw, str)]
    if len(values) == 2 and values[0][1] is None and values[1] == values[0]:
        return values[0][0]
    return None


def comparable_amount(data):
    if type(data.get("signed")) in (int, float) and (not legacy_quantity_issue(data) or data.get("qty_confirmed_at")):
        return abs(parse_quantity(data["signed"]))
    number, issue = assess_ocr_quantity(data.get("qty"))
    return number if not issue else None


def duplicate_evidence(row, data, other, candidate):
    folio = str(data.get("gd") or "").strip().lstrip("0")
    if not folio or folio != str(candidate.get("gd") or "").strip().lstrip("0"):
        return None
    evidence = {}
    for label, field in (("Emisor (RUT)", "issuer"), ("Fecha", "date"), ("Material", "desc")):
        current, previous = normalized(data.get(field)), normalized(candidate.get(field))
        evidence[label] = "Coincide" if current and current == previous else (
            "Difiere" if current and previous else "Sin evidencia"
        )
    current, previous = comparable_amount(data), comparable_amount(candidate)
    unit, other_unit = normalized(data.get("unit")), normalized(candidate.get("unit"))
    unit_conflict = bool(unit and other_unit and unit != other_unit)
    evidence["Cantidad"] = ("Coincide" if current == previous and not unit_conflict else "Difiere"
                            ) if current is not None and previous is not None else "Sin evidencia"
    same_document = bool(row["digest"]) and row["digest"] == other["digest"]
    same_source_page = same_document and row["number"] == other["number"]
    evidence["Documento SHA-256"] = ("Misma página" if same_source_page else "Mismo archivo"
                                     ) if same_document else "Archivo distinto"
    same_line = evidence["Material"] == evidence["Cantidad"] == "Coincide"
    if row["page_id"] == other["page_id"] and not same_line:
        return None
    if "Difiere" in (evidence["Emisor (RUT)"], evidence["Fecha"]):
        level = "Folio repetido con datos de cabecera distintos"
    elif same_line and (same_document or evidence["Emisor (RUT)"] == evidence["Fecha"] == "Coincide"):
        level = "Probable material repetido"
    elif same_source_page:
        level = "Página original repetida"
    else:
        level = "Posible copia o continuación"
    return {"ID": other["id"], "Archivo": other["source"], "Página": other["number"],
            "Evaluación": level, **evidence}
