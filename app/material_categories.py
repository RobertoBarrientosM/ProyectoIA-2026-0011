"""Versioned, local category decisions. Never infer quantities or rewrite descriptions."""
import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path

from rules import normalized

from perfil import MODE, PROFILE, ProfileError
CATALOG = PROFILE / "categorias.json"


def validate_catalog(catalog):
    if (not isinstance(catalog, dict) or catalog.get("schema_version") != 2
            or not isinstance(catalog.get("version"), str) or not catalog["version"].strip()):
        raise ValueError("El catálogo requiere schema_version 2 y una versión identificable")
    seen = set()
    for rule in catalog.get("reglas", []):
        if not rule.get("id") or rule["id"] in seen:
            raise ValueError("Identificador de regla vacío o duplicado")
        seen.add(rule["id"])
        if (not rule.get("categoria") or type(rule.get("prioridad")) is not int
                or type(rule.get("activo")) is not bool or not rule.get("patrones")):
            raise ValueError(f"Regla incompleta: {rule['id']}")
        for expression in rule["patrones"] + rule.get("exclusiones", []) + rule.get("requiere_alguno", []):
            try:
                re.compile(expression)
            except re.error as exc:
                raise ValueError(f"Patrón inválido en {rule['id']}: {exc}") from exc
    if catalog.get("categoria_residual"):
        if catalog["categoria_residual"] != "Otros" or not catalog.get("descripciones_residuales_verificables"):
            raise ValueError("La categoría residual requiere criterios verificables para Otros")
        for expression in catalog["descripciones_residuales_verificables"]:
            re.compile(expression)
    if not seen or not catalog.get("reglas_unidad_legacy"):
        raise ValueError("Faltan reglas de categoría o reglas de unidad conservadas")
    for rule in [*catalog["reglas"], *catalog["reglas_unidad_legacy"]]:
        if rule["categoria"] == "Contrapesos":
            rule["categoria"] = "Contrapeso"
    return catalog


@lru_cache(maxsize=4)
def _load(path, modified, size):
    catalog = validate_catalog(json.loads(Path(path).read_text(encoding="utf-8-sig")))
    return catalog, _compile(catalog), _signature(catalog)


def _catalog_state(path=None):
    path = Path(path or CATALOG)
    stat = path.stat()
    return _load(str(path), stat.st_mtime_ns, stat.st_size)


def load_categories(path=None):
    return _catalog_state(path)[0]


def validate_active_catalog():
    catalog = load_categories()
    if MODE == "operacional" and catalog["version"].casefold().startswith("sintetica"):
        raise ProfileError("El modo operacional requiere un catálogo autorizado, distinto del catálogo de ensayo.")
    return catalog


def category_names():
    catalog = load_categories()
    names = {rule["categoria"] for rule in catalog["reglas"] if rule["activo"]}
    if catalog.get("categoria_residual"):
        names.add(catalog["categoria_residual"])
    return names


def category_options():
    """Current canonical choices, in Spanish alphabetical order, without free text."""
    return ["Por clasificar", *sorted(category_names() - {"Por clasificar"}, key=normalized)]


def _prepare(description, catalog):
    text = normalized(description)
    # Prefix removal is only for matching. The caller's text is never changed.
    for _ in range(4):
        previous = text
        for prefix in catalog.get("prefijos_comparacion", []):
            text = re.sub(prefix, "", text).strip()
        if text == previous:
            break
    return text


def _signature(catalog):
    return hashlib.sha256(json.dumps(catalog, sort_keys=True, ensure_ascii=False).encode("utf8")).hexdigest()


def _compile(catalog):
    return [(rule, [re.compile(p) for p in rule["patrones"]],
             [a for value in rule.get("variantes", []) if (a := _prepare(value, catalog))],
             [re.compile(p) for p in rule.get("exclusiones", [])],
             [re.compile(p) for p in rule.get("requiere_alguno", [])])
            for rule in catalog["reglas"] if rule["activo"]]


def _matches(text, compiled):
    return [rule for rule, patterns, aliases, excluded, required in compiled
            if (any(pattern.search(text) for pattern in patterns)
                or any(text == alias or text.startswith(alias + " ") for alias in aliases))
            and not any(pattern.search(text) for pattern in excluded)
            and (not required or any(pattern.search(text) for pattern in required))]


def classify_material(description, historical_category=None, catalog=None, *, identified_row=False):
    if catalog is None:
        catalog, compiled, signature = _catalog_state()
    else:
        catalog = validate_catalog(catalog)
        compiled, signature = _compile(catalog), _signature(catalog)
    text = _prepare(description, catalog)
    matches = _matches(text, compiled)
    top = max((rule["prioridad"] for rule in matches), default=None)
    winners = [rule for rule in matches if rule["prioridad"] == top]
    categories = {rule["categoria"] for rule in winners}
    reason = "Sin una regla verificable para la descripción"
    state = "desconocido"
    if winners:
        state = "reconocido" if len(categories) == 1 else "ambiguo"
        reason = winners[0].get("criterio", "Coincidencia específica del objeto")
        if len(categories) > 1:
            reason = "Compiten reglas de la misma prioridad: " + ", ".join(sorted(categories))
        elif not any(rule.get("agrupado") for rule in winners):
            # Commas inside decimal dimensions are not separators of materials.
            fragments = re.split(r"(?<!\d),|,(?!\d)|;|\s+(?:y|mas|\+)\s+", str(description or ""), flags=re.I)
            other = set()
            for fragment in fragments[1:]:
                found = _matches(_prepare(fragment, catalog), compiled)
                priority = max((rule["prioridad"] for rule in found), default=None)
                other.update(rule["categoria"] for rule in found if rule["prioridad"] == priority)
            if other - categories:
                categories.update(other)
                state = "ambiguo"
                reason = "La fila agrupa familias distintas; confirma la familia de la cantidad documental"
    elif not text or not re.search(r"[a-z]", text):
        state = "ambiguo"
        reason = "Descripción ausente o sin nombre de material verificable"
    elif any(re.search(pattern, text) for pattern in catalog.get("terminos_ambiguos", [])):
        state = "ambiguo"
        reason = "Término sin contexto suficiente para identificar la familia"
    residual = catalog.get("categoria_residual")
    if (residual and identified_row and state == "desconocido" and any(
            re.search(pattern, text) for pattern in catalog.get("descripciones_residuales_verificables", ()))):
        categories = {residual}
        state = "reconocido"
        reason = "Material identificado en una fila documental sin familia específica"
    condition = [label for label, pattern in catalog.get("condiciones", {}).items() if re.search(pattern, normalized(description))]
    category = next(iter(categories)) if state == "reconocido" else "Por clasificar"
    return {"category": category, "category_status": state, "category_candidates": sorted(categories),
            "category_rules": sorted(rule["id"] for rule in winners), "category_reason": reason,
            "catalog_version": catalog["version"], "catalog_digest": signature,
            "category_input": description, "material_conditions": condition,
            "historical_category": historical_category,
            "historical_category_disagrees": bool(historical_category and state == "reconocido"
                                                   and normalized(historical_category) != normalized(category))}
