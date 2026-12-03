"""Operational routes evidenced by a transfer observation on one page."""
import re
from statistics import median

from center_catalog import VERSION, active_catalog
from rules import PATIOS, movement_type, named_external, normalized, outside_scope

TRANSFER = re.compile(
    r"(?:^\s*desde\b|\b(?:traslado|retiro)(?:\s+de\s+material(?:es)?)?"
    r"(?:\s+no\s+constituye\s+venta)?[\s,;:]+(?:desde|de)\b)[ :,-]*", re.I
)
REJECT = re.compile(r"\b(?:no\s+(?:trasladar|retirar|se\s+autoriza)|(?:se\s+propone|podr[ií]a|se\s+eval[uú]a|se\s+solicita)\s+(?:el\s+)?(?:trasladar|traslado|retirar|retiro))\b", re.I)
LABEL = re.compile(r"^observaci[oó]n(?:es)?\b\s*[:.-]?\s*", re.I)
ROUTE_LABEL = re.compile(r"^origen\b\s*[:.-]?\s*", re.I)
BOUNDARY = re.compile(r"^(?:\d{4,}\b|(?:dir\.?\s*(?:origen|destino)|direcci[oó]n|pto\.?|punto|total|timbre|ruta|"
                      r"señor(?:es)?|r\.?u\.?t|firma|transportista|fecha|c[oó]digo|producto|cantidad)\b)", re.I)
SEPARATOR = re.compile(r"(?:\s+|\s*[,;]\s*)(?:hacia|hasta|a)\s+", re.I)
DEST_LABEL = re.compile(r"\s*[,;]?\s+destino\b\s*[:.-]?\s*", re.I)
RESOLVED = {"exacta", "alias cotejado"}
ROUTE_VERSION = "2026.11.26.v0.8.2"


def _text(line):
    return " ".join(w[0] for w in sorted(line, key=lambda w: w[1])).strip()


def _center_y(line):
    return median(w[2] + w[4] / 2 for w in line)


def _parts(text, *, labeled=False):
    text = LABEL.sub("", text)
    if REJECT.search(text):
        return None
    if match := TRANSFER.search(text):
        route = text[match.end():]
        separator = SEPARATOR
    elif labeled and ROUTE_LABEL.match(text):
        route = ROUTE_LABEL.sub("", text)
        separator = DEST_LABEL
    else:
        return None
    route = re.split(r"(?:\s*;\s*|\n|\s+)(?=(?:embarcaci[oó]n|traslada\s+bza|"
                     r"transportista|valor referencial)\b)", route, maxsplit=1, flags=re.I)[0]
    pieces = separator.split(route, maxsplit=1)
    return tuple(part.strip(" \t,;:-.") for part in pieces) if len(pieces) == 2 else (route.strip(" ,;:-."), "")


def observation_blocks(lines):
    """Read adjacent physical lines only in an observation or the body of the guide."""
    ordered = sorted((line for line in lines if line), key=_center_y)
    flat = [w for line in ordered for w in line]
    table = next((w for w in flat if normalized(w[0]) == "cantidad" and any(
        normalized(code[0]) == "codigo" and code[1] < w[1]
        and abs(code[2] - w[2]) < max(12, w[4]) for code in flat)), None)
    def is_material(line):
        if not table:
            return False
        return any(w[1] < table[1] * .22 and re.fullmatch(r"\d{4,}", w[0])
                   and abs((w[2]+w[4]/2) - _center_y(line)) < max(7, w[4]/2) for w in flat)
    def adjacent(first, second):
        height = median(w[4] for w in first + second)
        return (0 <= _center_y(second) - _center_y(first) <= max(15, height * 2.5)
                and abs(min(w[1] for w in first) - min(w[1] for w in second)) <= max(75, height * 7))
    blocks = []
    for i, line in enumerate(ordered):
        text = _text(line)
        explicit = bool(LABEL.match(text))
        in_body = bool(table and _center_y(line) > table[2] + table[4] * 1.5)
        previous_label = i > 0 and bool(re.fullmatch(r"observaci[oó]n(?:es)?\s*[:.-]?\s*", _text(ordered[i-1]), re.I))
        attached = previous_label and adjacent(ordered[i-1], line)
        if not (explicit or attached or in_body) or is_material(line):
            continue
        if not _parts(text, labeled=explicit or attached or in_body):
            continue
        selected = [line]
        for next_line in ordered[i+1:i+4]:
            next_text = _text(next_line)
            if (BOUNDARY.match(next_text) or LABEL.match(next_text) or ROUTE_LABEL.match(next_text)
                    or TRANSFER.search(next_text) or is_material(next_line) or not adjacent(selected[-1], next_line)):
                break
            # Keep the complete observation when its next line continues the
            # same note. Ignore neighbouring cells and new sections.
            current = _parts(" ".join(_text(x) for x in selected), labeled=True)
            continuation = (re.match(r"^(?:\d+|[IVXLCDM]{1,4}|SW|NORTE|SUR|\([^)]*\)|"
                                     r"AUTORIZAD[OA]|EMBARCACI[OÓ]N|CONSTITUYE\s+VENTA)\b", next_text, re.I)
                            or re.search(r"\b(?:patio|centro|isla|bodega|bah[ií]a|r[ií]o|hacia)\s*$", _text(selected[-1]), re.I)
                            or _text(selected[-1]).endswith((",", "(")))
            if current and all(current) and not continuation:
                break
            selected.append(next_line)
        prefix = [_text(ordered[i-1])] if attached else []
        raw = "\n".join(prefix + [_text(x) for x in selected])
        parts = _parts(" ".join(raw.splitlines()), labeled=True)
        if parts and (explicit or attached or TRANSFER.search(raw) or all(parts)):
            tokens = [w for x in selected for w in x]
            bounds = (min(w[1] for w in tokens)-4, min(w[2] for w in tokens)-4,
                      max(w[1]+w[3] for w in tokens)+9, max(w[2]+w[4] for w in tokens)+4)
            blocks.append((raw, parts, bounds))
    return blocks


def _endpoint(catalog, value, header, field, previous):
    if outside_scope(value):
        return {"raw":value, "method":"excluido"}
    result = catalog.resolve(value, issuer=header.get("issuer"), field=field)
    if result["method"] in RESOLVED or result["method"] == "ambiguo":
        return result
    if field == "dest":
        verified = previous.get("dest")
        legal = header.get("recipient_name")
        evidence = previous.get("recycling_provider") or previous.get("recipient_legal_name") or (
            verified if previous.get("origin") in PATIOS and legal and normalized(verified) == normalized(legal) else None)
        if evidence and verified and value and normalized(value) in {normalized(verified), normalized(legal)}:
            return {"raw": value, "id": normalized(verified), "kind":"proveedor", "name": verified,
                    "method":"alias cotejado", "alias_evidence":"Destinatario verificado por las reglas documentales vigentes"}
    # The printed header can corroborate an explicit endpoint absent from the catalog.
    if named_external(value) and normalized(value) == normalized(previous.get(field)):
        return {"raw": value, "id": normalized(value), "name": value,
                "kind": "externo", "method": "exacta", "alias_evidence": "Coincide con el encabezado documental"}
    return result


def corroborate_header(header, previous, *, digital):
    """Resolve explicit field readings without replacing legal or issue fields."""
    try:
        catalog = active_catalog()
    except (OSError, ValueError):
        return previous
    readings = header.get("documentary_location_readings", {})
    result = dict(previous)
    evidence = {}
    issues = {}
    for field in ("origin", "dest"):
        values = readings.get(field, [])
        if field == "dest":
            values = values + readings.get("shipping", [])
        endpoints = [_endpoint(catalog, value, header, field, previous) for value in values]
        evidence[field] = endpoints
        known = {e["id"]:e for e in endpoints if e.get("method") in RESOLVED}
        indistinct = any(e["method"] == "ambiguo" or
                         re.search(r"\?|…|\.\.\.", e["raw"])
                         or (not digital and e["method"] == "sugerencia OCR"
                             and re.match(r"^(?:aysen )?centr[o0]\b", normalized(e["raw"]))
                             and re.search(r"\d", e["raw"])) for e in endpoints)
        if len(known) > 1 or indistinct or (len(values) > 1 and any(e["method"] not in RESOLVED for e in endpoints)
                                           and (field == "origin" or header.get("destination_conflict"))):
            result[field] = None
            issues[field] = ("Las lecturas de origen requieren cotejo." if field == "origin"
                             else "Las lecturas de destino requieren cotejo.")
            continue
        if not result.get("excluded") and len(known)==1:
            endpoint = next(iter(known.values()))
            accepted = result.get(field)
            if (endpoint["kind"] in ("patio", "centro")
                    and (normalized(endpoint["raw"]) == normalized(accepted)
                         or (not accepted and len(values) == 1
                             and not (field == "dest" and (header.get("recipient_conflict")
                                      or header.get("destination_conflict")
                                      or previous.get("documentary_route_conflict")))))):
                result[field] = endpoint["name"]
        if field == "dest" and not result.get("excluded") and not result["dest"] and not readings.get("dest"):
            shipping = header.get("shipping_dest_raw")
            if (shipping and named_external(shipping) and not outside_scope(shipping)
                    and not (header.get("recipient_conflict") or header.get("destination_conflict")
                             or previous.get("documentary_route_conflict"))):
                result["dest"] = shipping
    result["route_header_evidence"] = evidence
    result["route_header_issues"] = issues
    return result


def _route(origin, dest):
    if all(e.get("method") in RESOLVED for e in (origin, dest)):
        return {"origin":origin["name"], "dest":dest["name"]}


def _valid_pair(pair):
    origin, dest = pair["origin"], pair["dest"]
    return bool(movement_type(origin, dest) or (
        normalized(origin) != normalized(dest) and named_external(origin) and named_external(dest)
    ))


def _supported_previous(catalog, header, previous, *, digital):
    """Build a fallback only from a valid route with documented endpoints."""
    origin, dest = previous.get("origin"), previous.get("dest")
    if (previous.get("excluded") or previous.get("documentary_route_conflict")
            or header.get("destination_conflict") or header.get("origin_observation_conflict")
            or not _valid_pair({"origin": origin, "dest": dest})):
        return None
    endpoints = {field: _endpoint(catalog, previous[field], header, field, previous)
                 for field in ("origin", "dest")}
    if not _route(endpoints["origin"], endpoints["dest"]):
        return None

    def matching(fields, side):
        return [{"field": field, "raw": header[field]} for field in fields if header.get(field)
                and _endpoint(catalog, header[field], header, side, previous).get("id") == endpoints[side]["id"]]

    direct_origin = matching(("origin_document",), "origin")
    observed_origin = matching(("origin_observation_raw",), "origin")
    issue_origin = [] if header.get("emission_place_conflict") else matching(
        ("emission_place_raw", "emission_place_crop", "emission_place_reread"), "origin")
    # The place of issue can corroborate physical dispatch; it cannot supply it alone.
    if (not (direct_origin or observed_origin)
            or (not digital and (catalog.risky(endpoints["origin"]) or not direct_origin)
                and not ((direct_origin and observed_origin) or issue_origin))):
        return None
    documented_dest = matching(("dest_raw", "shipping_dest_raw"), "dest")
    if endpoints["dest"]["kind"] == "proveedor" and not header.get("recipient_conflict"):
        documented_dest += matching(("recipient_name",), "dest")
    if not documented_dest:
        return None
    return {"origin": origin, "dest": dest, "endpoints": endpoints,
            "support": {"origin": direct_origin + observed_origin + issue_origin, "dest": documented_dest}}


def _compatible_with_previous(observation, final):
    """Require positive textual compatibility without promoting fuzzy matches."""
    administrative = {"aysen", "centro", "patio", "rio", "base", "bodega"}
    distinct_patios = {normalized(name).split()[-1] for name in PATIOS}
    anchored = False
    for index, field in enumerate(("origin", "dest")):
        known = final["endpoints"][field]
        readings = [observation[field]]
        if repeated := observation.get("reread_endpoints"):
            readings.append(repeated[index])
        if any(r.get("method") == "excluido" or r.get("reason") or
               (r.get("id") and r["id"] != known["id"]) for r in readings):
            return False
        nonempty = [r for r in readings if normalized(r["raw"])]
        if not nonempty:
            continue
        tokens = [set(normalized(r["raw"]).split()) for r in nonempty]
        known_numbers = re.findall(r"\d+", known["name"])
        if any(re.findall(r"\d+", reading["raw"]) != known_numbers for reading in nonempty):
            return False
        if known["kind"] == "patio":
            different = distinct_patios - {normalized(known["name"]).split()[-1]}
            if any(words & (different | {"vertedero"}) for words in tokens):
                return False
        if any(r.get("id") == known["id"] for r in nonempty):
            anchored = True
            continue
        # Require the distinctive words literally. A distorted word by itself
        # cannot identify the endpoint or override a conflicting recognized name.
        words = set(normalized(known["name"]).split()) - administrative
        if known["kind"] == "patio":
            words.add("patio")
        if not words or not any(words <= reading for reading in tokens):
            return False
        anchored = True
    return anchored


def _corroborated_ocr(initial, repeated):
    if repeated.get("method") not in RESOLVED:
        return False
    if initial.get("method") in RESOLVED:
        return initial["id"] == repeated["id"]
    return (initial.get("method") == "sugerencia OCR"
            and re.findall(r"\d+", initial["raw"]) == re.findall(r"\d+", repeated["name"])
            and any(c["id"] == repeated["id"] for c in initial["candidates"]))


def _confirmed_endpoints(observations, previous, conflict):
    """Retain only endpoints consistently identified across the available readings."""
    result = {}
    for index, field in enumerate(("origin", "dest")):
        candidates = [obs.get("confirmed", {}).get(field, obs[field]) for obs in observations]
        candidates.extend(obs["reread_endpoints"][index] for obs in observations
                          if obs.get("reread_endpoints"))
        if conflict:
            candidates.extend(previous.get("route_header_evidence", {}).get(field, ()))
        candidates = [c for c in candidates if normalized(c["raw"])]
        if candidates and all(c["method"] in RESOLVED for c in candidates):
            names = {c["name"] for c in candidates}
            if len(names) == 1:
                result[field] = next(iter(names))
        elif not candidates and not previous.get("route_header_issues", {}).get(field) and previous.get(field):
            result[field] = previous[field]
    return result


def evaluate(lines, header, previous, doc, page, *, digital=False, reread=None, catalog=None):
    blocks = observation_blocks(lines)
    if not blocks:
        return None
    try:
        catalog = catalog if catalog is not None else active_catalog()
    except (OSError, ValueError):
        return None
    fields = ("origin_document","dest_raw","shipping_dest_raw","emission_place_raw","recipient_name",
              "recipient_address","carrier","documentary_location_readings","issuer_name_raw")
    evidence = {"version":ROUTE_VERSION, "catalog_version":VERSION, "catalog_sha256":catalog.sha256,
                "file":doc, "page":page, "source":"PDF digital" if digital else "OCR",
                "header":{field:header.get(field) for field in fields},
                "previous":{field:previous.get(field) for field in ("origin","dest","control_patio")},
                "observations":[], "alternatives":[]}
    pairs, reasons = {}, set()
    for raw, parts, bounds in blocks:
        origin, dest = (_endpoint(catalog,value,header,field,previous)
                        for value,field in zip(parts,("origin","dest")))
        item = {"literal":raw,"origin":origin,"dest":dest,"bounds":bounds}
        evidence["observations"].append(item)
        pair = _route(origin,dest)
        if not digital and (any(catalog.risky(e) for e in (origin,dest))
                            or not pair or any(re.search(r"(?:…|\.\.\.|\?)", part) for part in parts)):
            crop = reread(bounds) if reread else None
            item["reread"] = crop
            repeated = _parts(crop, labeled=True) if crop else None
            if repeated:
                readings = [_endpoint(catalog,value,header,field,previous)
                            for value,field in zip(repeated,("origin","dest"))]
                item["reread_endpoints"] = readings
                if alternative := _route(*readings):
                    pairs[tuple(alternative.values())] = alternative
            else:
                readings = []
            if readings and all(_corroborated_ocr(a,b) for a,b in zip((origin,dest),readings)):
                origin, dest = readings
                pair = _route(origin,dest)
            elif pair or repeated:
                reasons.add("La relectura localizada falta o discrepa en un elemento distintivo.")
        if not pair:
            reasons.add("Falta un extremo o no hay una identificación inequívoca del recorrido.")
        else:
            item["confirmed"] = {"origin": origin, "dest": dest}
            pairs[tuple(pair.values())] = pair
    printed_destinations = [_endpoint(catalog, header.get(field), header, "dest", previous)
                            for field in ("dest_raw", "shipping_dest_raw")]
    observed_pair = next(iter(pairs.values())) if len(pairs) == 1 else None
    independent_conflict = False
    if observed_pair:
        other_patio = {e["name"] for e in printed_destinations if e.get("kind")=="patio"} - {observed_pair["dest"]}
        both_printed = all(e.get("kind")=="patio" for e in printed_destinations)
        verified_external = previous.get("dest") and (previous.get("recipient_legal_name") or
                            previous.get("recycling_provider")) and previous.get("origin") in PATIOS
        if (both_printed and other_patio) or (verified_external and previous["dest"] != observed_pair["dest"]):
            independent_conflict = True
            reasons.add("El encabezado o una ruta acreditada aporta evidencia independiente de otro recorrido.")
            for other in sorted(other_patio | ({previous["dest"]} if verified_external else set())):
                candidate = {"origin":previous.get("origin"), "dest":other}
                if candidate["origin"] and movement_type(candidate["origin"], other):
                    pairs[tuple(candidate.values())] = candidate
    if observed_pair:
        printed = {}
        for field, readings in previous.get("route_header_evidence", {}).items():
            if not previous.get("route_header_issues", {}).get(field):
                names = {e["name"] for e in readings if e["method"] in RESOLVED
                         and e.get("kind") in ("centro", "patio", "proveedor")}
                if len(names) == 1:
                    printed[field] = next(iter(names))
        if len(printed) == 2 and _valid_pair(printed) and printed != observed_pair:
            independent_conflict = True
            reasons.add("El recorrido del encabezado y la observación identifican ubicaciones distintas.")
            pairs[(printed["origin"], printed["dest"])] = printed
    if len(pairs) > 1:
        reasons.add("Se encontraron recorridos documentales incompatibles.")
    evidence["alternatives"] = [pair for pair in pairs.values() if _valid_pair(pair)]
    if observed_pair and not _valid_pair(observed_pair):
        reasons.add("El recorrido debe unir ubicaciones distintas e identificables.")
    if any(e.get("method")=="excluido" for item in evidence["observations"] for e in (item["origin"],item["dest"])):
        evidence["excluded"] = True
    if previous.get("excluded"):
        evidence["excluded"] = True
        reasons.add("El documento está fuera del alcance por Base Melinka.")
    if reasons or not observed_pair or evidence.get("excluded"):
        if (not independent_conflict and len(pairs) <= 1 and not evidence.get("excluded")
                and (not observed_pair or _valid_pair(observed_pair))):
            prior = _supported_previous(catalog, header, previous, digital=digital)
            if prior and all(_compatible_with_previous(item, prior) for item in evidence["observations"]):
                return evidence | {"state": "propuesta", "decision_source": "respaldo documental anterior",
                                   "observation_warnings": sorted(reasons), "final": prior}
        return evidence | {"state":"pendiente","reason":" ".join(sorted(reasons)),
                           "confirmed_endpoints": _confirmed_endpoints(evidence["observations"], previous,
                                                                       independent_conflict)}
    evidence["difference"] = {field:{"previous":previous.get(field),"observation":observed_pair[field]}
                              for field in ("origin","dest") if normalized(previous.get(field)) !=
                              normalized(observed_pair[field])}
    source = next(item["confirmed"] for item in evidence["observations"]
                  if item.get("confirmed") and _route(item["confirmed"]["origin"],item["confirmed"]["dest"]) == observed_pair)
    final = observed_pair | {"endpoints":source}
    return evidence | {"state":"propuesta","decision_source":"observación verificada","final":final}


def pending_route(data):
    route = data.get("route_observation") or {}
    resolution = data.get("route_observation_resolution") or {}
    return (route.get("state") == "pendiente"
            and not (resolution.get("actor") and resolution.get("reason")
                     and all(resolution.get(k) == data.get(k) for k in ("origin","dest"))))


def review_routes(entries):
    unresolved = [e["data"]["route_observation"] for e in entries if pending_route(e["data"])]
    observed = [e["data"] for e in entries if e["data"].get("route_observation")]
    proposed = {(data.get("origin"), data.get("dest")) for data in observed if not pending_route(data)}
    proposed = {pair for pair in proposed if all(pair) and movement_type(*pair)}
    if not unresolved and len(proposed) < 2:
        return False, []
    alternatives = proposed | {(p["origin"],p["dest"]) for route in unresolved for p in route["alternatives"]}
    # With only one possible route it can be cotejada or edited directly.
    return True, sorted(alternatives) if len(alternatives) > 1 else []

