"""Versioned and deliberately narrow documentary operational rules.
Applied only to new extractions; never to historical approvals or manual corrections.
"""
from perfil import ISSUER, PROVIDER, SETTINGS
import re
from rules import PATIOS, PATIO_ALVAREZ, location, normalized, outside_scope

VERSION = "2026.11.11.v0.5.3"
ISSUER_FIORDOS = ISSUER
CENTERS = SETTINGS["variantes_centros"]


def _center_key(value):
    if re.search(r"\d\s*[/.-]\s*\d", str(value or "")):
        return None
    match = re.fullmatch(r"(?:aysen )?centr?o ([a-z][a-z0-9 ]{2,60})", normalized(value))
    if not match:
        return None
    name = re.sub(r"(?<=[a-z])(?=\d)", " ", match[1])
    if re.search(r"\b(?:sii|oficina|calle|direccion|rut|fecha)\b", name):
        return None
    return name


def emission_center(initial, crop):
    """Resolve a named centre from its own label, retaining both literal readings."""
    first, second = _center_key(initial), _center_key(crop)
    if first and second and first != second:
        # A separate numeric reading can corroborate a last-character I/1.
        if not (second.endswith(" 1") and first == second[:-2] + " i"):
            return None, True
    if first and first == second and re.search(r"\bcentro\b", normalized(initial)):
        chosen = initial
    else:
        chosen = crop if second else initial if first else None
    return chosen.strip(' :;•"') if chosen else None, False


def documentary_operations(header, context, origin, destination, provider, excluded):
    result = {"origin": origin, "dest": destination, "recycling_provider": provider,
              "excluded": excluded, "document_rule_version": VERSION,
              "legal_recipient": header.get("recipient_name"),
              "physical_destination": header.get("destination_document"),
              "origin_center": None, "control_patio": None, "route_evidence": []}
    evidence = result["route_evidence"]
    if excluded or provider:
        point = header.get("emission_center_candidate")
        center = _center_key(point)
        physical = header.get("origin_document")
        if not physical and center and re.search(
            rf"\b(?:desde|de) centro {re.escape(center)}\b", normalized(context)
        ):
            physical = point
        if provider and physical and location(physical) not in PATIOS:
            result["origin"] = physical
            result["documentary_origin_proposal"] = physical
            evidence.append({"field": "origen", "raw": physical,
                             "criterion": "Centro físico respaldado por la guía"})
        result["control_patio"] = (result["origin"] if result["origin"] in PATIOS
                                   else destination if destination in PATIOS else None)
        return result
    emission = normalized(header.get("emission_place_raw"))
    origin_raw = normalized(header.get("origin_document"))
    center_candidates = {name for name, variants in CENTERS.items()
                         if origin_raw in variants or emission in variants}
    center = next(iter(center_candidates)) if len(center_candidates) == 1 else None
    text = normalized(context)
    observation_raw = "\n".join(line for line in context.splitlines() if re.search(
        r"\b(?:desde|constituye|contituye|destino momentaneo|hacia bodega)\b", normalized(line)))
    observations = normalized(observation_raw)
    shipping = normalized(header.get("shipping_dest_raw"))
    if header.get("issuer") == ISSUER_FIORDOS and center:
        result["origin_center"] = center
        evidence.append({"field": "emission_place_raw", "raw": header.get("emission_place_raw"),
                         "center": center, "role": "Centro documental; no prueba por sí solo el tramo"})
        internal = header.get("recipient_tax_id") == ISSUER_FIORDOS
        traslado = bool(re.search(r"\btraslado\b", observations) and re.search(r"\bbodega\b", observations))
        center_observed = any(alias in observations for alias in {
            normalized(center), normalized(center).replace("isla ", "ista "),
            normalized(center).replace("isla ", "isia "), "silote rodriguez" if center=="Islote Rodríguez" else normalized(center)})
        aysen_band = shipping in {"aysen", "aysen camino chacabu", "aysen camino chacabuco"}
        bodega_aysen = bool(re.search(r"\bbodega (?:aquachile )?aysen\b", observations))
        teresa_provenance = bool(re.search(r"\bdesde (?:centro )?(?:isla teresa|isia teresa|teresa|tersa)\b", observations))
        conflicting_patio = destination in PATIOS and destination != PATIO_ALVAREZ
        if not origin and not header.get("recipient_conflict") and not header.get("destination_conflict"):
            if not conflicting_patio and (center == "Isla Colorada" and internal and traslado and center_observed and aysen_band
                    or center == "Isla Teresa" and aysen_band and bodega_aysen and traslado and teresa_provenance):
                result.update(origin=center, dest=PATIO_ALVAREZ,
                              physical_destination=header.get("shipping_dest_raw"),
                              operational_confirmation="Regla documental " + VERSION + " · ingreso respaldado hacia Bodega Aysén")
                evidence.extend([
                    {"field": "shipping_dest_raw", "raw": header.get("shipping_dest_raw")},
                    {"field": "observaciones", "raw": observation_raw, "criterion": "Traslado hacia bodega corroborado"}])
            elif not conflicting_patio and center_observed and traslado and (internal or center == "Islote Rodríguez"):
                result["origin"] = center
                # The printed string is not an approved alias of a patio.
                if center == "Islote Rodríguez" and shipping == "los fiordos puerto en chile":
                    result.update(suggested_control_patio=PATIO_ALVAREZ,
                                  route_review_reason="Confirma la ruta hacia Patio Álvarez: el destino impreso es Los Fiordos Puerto en Chile.")
                evidence.append({"field": "observaciones", "raw": observation_raw,
                                 "criterion": "Centro corroborado; destino operacional aún sin confirmar"})
    # Verified tax identity, or exact legal name + exact documentary street.
    recipient = normalized(header.get("recipient_name"))
    address = normalized(header.get("recipient_address") or header.get("destination_document"))
    provider_name = recipient in SETTINGS["nombres_proveedor"]
    provider_tax = header.get("recipient_tax_id") == PROVIDER
    if (origin == PATIO_ALVAREZ and destination not in PATIOS and provider_name
            and (provider_tax or address in SETTINGS["direcciones_proveedor"]
                 or (address == SETTINGS["direccion_ocr_proveedor"] and re.search(r"\bpara reparacion\b", text)))
            and not header.get("recipient_conflict") and not header.get("destination_conflict")):
        result.update(dest=SETTINGS["alias_proveedor"], recipient_legal_name=header.get("recipient_name"),
                      recipient_operational_alias=SETTINGS["alias_proveedor"])
        evidence.append({"rule": "PROVEEDOR-RUT", "tax_id_raw": header.get("recipient_tax_id_raw"),
                         "identity_basis": ("RUT documental confirmado" if provider_tax else
                                            "Nombre completo, dirección y finalidad cotejados; RUT OCR sin verificar"),
                         "legal_name_raw": header.get("recipient_name"), "address_raw": header.get("recipient_address"),
                         "purpose": "Para reparación" if re.search(r"\bpara reparacion\b", text) else None})
    # Keep the existing verified routes ahead of the generic center proposal.
    # A dispatch origin and an issue location may legitimately differ.
    if (not result["origin"] and (result["dest"] or header.get("destination_document"))
            and not header.get("origin_observation_conflict")
            and (not result["dest"] or not (header.get("recipient_conflict") or header.get("destination_conflict")))):
        observed = header.get("origin_observation_raw")
        point = header.get("emission_center_candidate")
        if (observed and re.fullmatch(r"[a-z][a-z0-9 ]{2,79}", normalized(observed))
                and not re.search(r"\b(?:sii|sin lectura|sin informacion|por confirmar|desconocido)\b", normalized(observed))):
            origin_text = re.sub(r"\s+COD(?:IGO)?\.?\s+\d+$", "", observed, flags=re.I)
            origin_text = re.sub(r"(?<=[A-Za-z])(?=\d)", " ", origin_text).title()
            proposed = location(origin_text)
            basis = ("origin_observation_raw", observed, "Origen físico indicado en la guía")
        else:
            proposed = None
        if proposed and normalized(proposed) != normalized(result["dest"]):
            if outside_scope(proposed):
                result["excluded"] = True
            else:
                result["origin"] = proposed
                result["origin_center"] = point
                result["documentary_origin_proposal"] = proposed
                field, raw, criterion = basis
                evidence.append({"field":field, "raw":raw, "crop":header.get("emission_place_crop"),
                                 "reread":header.get("emission_place_reread"), "criterion":criterion})
    header_dest = normalized(header.get("destination_document"))
    header_patio = location(header.get("destination_document"))
    # A bare patio name is evidence of a conflict only. It is never promoted
    # here to an operational destination.
    short_patios = {"cardonal": "Patio Cardonal", "alvarez": PATIO_ALVAREZ, "lavoz": "Patio Lavoz"}
    header_patio = short_patios.get(header_dest, header_patio)
    footer_patios = {location(match[1]) for line in context.splitlines()
                     if "origen" in normalized(line)
                     and (match := re.search(r"\bdestino (?:bodega )?(patio (?:rio )?(?:cardonal|alvarez|lavoz))\b",
                                             normalized(line)))}
    if header_patio in PATIOS and any(patio in PATIOS and patio != header_patio for patio in footer_patios):
        values = sorted({header_patio, *footer_patios})
        result.update(dest=None, documentary_route_conflict=values,
                      route_review_reason="El destino del encabezado y la observación difieren: " + " / ".join(values))
        observed_destinations = [line for line in context.splitlines()
                                 if "origen" in normalized(line) and "destino" in normalized(line)]
        evidence.append({"field": "destino", "criterion": "Contradicción documental", "values": values,
                         "header_raw": header.get("destination_document"), "observations_raw": observed_destinations})
    result["control_patio"] = (result["origin"] if result["origin"] in PATIOS else
                               result["dest"] if result["dest"] in PATIOS else None)
    return result

