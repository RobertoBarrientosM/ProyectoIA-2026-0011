"""Date roles are anchored to printed labels, never to a transport-date fallback."""
from perfil import ISSUER
import datetime
import re

VERSION = "fecha-etiquetada-2026.11.11.2"


def parse_document_date(raw, *, reconstruct=False):
    text = re.sub(r"\s+", "", str(raw or ""))
    match = re.fullmatch(r"(\d{2})[/'.-](\d{2})[/'.-](\d{4})", text)
    rebuilt = False
    if not match and reconstruct:
        match = re.fullmatch(r"(\d{2})[/'.-](\d{2})(\d{4})", text)
        rebuilt = bool(match)
    if not match:
        return None, False
    try:
        value = datetime.date(int(match[3]), int(match[2]), int(match[1]))
        return (value.isoformat(), rebuilt) if 2000 <= value.year <= 2100 else (None, False)
    except ValueError:
        return None, False


def date_fields(flat, norm, cy, read_cell=None, issuer=None, read_emission=None):
    labels = [w for w in flat if re.fullmatch(r"F[EAOC]CH[AE0O][:.]?", norm(w[0])) and cy(w) < 720]
    # A damaged "Fecha" label can be recovered only in the verified Fiordos
    # right-hand tax/date/expiry block. Transport headings do not satisfy this.
    if issuer == ISSUER:
        for expiry in list(labels):
            row = [w for w in flat if abs(cy(w)-cy(expiry)) < 10 and w[1] > expiry[1]+expiry[3]-1]
            if expiry[1] < 500 or not any(re.match(r"V[EOA]N[CO]", norm(w[0])) for w in row):
                continue
            tax = [w for w in flat if re.fullmatch(r"R[.]?U[.]?T[.:]?",norm(w[0]))
                   and abs(w[1]-expiry[1]) < 25 and 32 < cy(expiry)-cy(w) < 65]
            if len(tax)==1:
                middle = (cy(expiry)+cy(tax[0]))/2
                if not any(abs(cy(w)-middle)<10 and abs(w[1]-expiry[1])<25 for w in labels):
                    labels.append(("Fecha",expiry[1],middle-expiry[4]/2,expiry[3],expiry[4]))
    candidates = []
    emission_labels = []
    allow_reconstruction = issuer == ISSUER
    for label in labels:
        same = sorted((w for w in flat if abs(cy(w)-cy(label)) < 10
                       and w[1] >= label[1]+label[3]-1), key=lambda w:w[1])
        tag = norm(" ".join(w[0] for w in same[:2]))
        role = ("departure" if tag.startswith(("SALIDA","SAUDA","SAUOA")) else
                "arrival" if tag.startswith(("LLEGADA","LLEOAOR","LLEGAOA")) else
                "expiry" if tag.startswith(("VENC", "VTO", "VONC", "VANO")) else "emission")
        readings = []
        if role == "emission":
            emission_labels.append(label)
            end = min(label[1]+380, 1600)
            tokens = [w for w in same if w[1] < end]
            readings.append((" ".join(w[0] for w in tokens), "initial", None))
        else:
            # Transport cells place their values below their own column headings.
            right = min((w[1] for w in labels if w[1] > label[1]+20
                         and abs(cy(w)-cy(label)) < 16), default=label[1]+180)
            tokens = sorted((w for w in flat if label[1]-25 < w[1] < right-5
                             and 10 < cy(w)-cy(label) < 48), key=lambda w:w[1])
            readings.append((" ".join(w[0] for w in tokens), "initial", None))
        def add(raw, source, bounds):
            # Preserve every literal, even failed readings and multiple candidates.
            chunks = re.findall(r"(?<!\d)\d{2}\s*[/'.-]\s*\d{2}\s*[/'.-]?\s*\d{4}(?!\d)", raw or "")
            for chunk in chunks or [raw]:
                value, rebuilt = parse_document_date(chunk, reconstruct=allow_reconstruction)
                candidates.append({"role": role, "raw": chunk, "reading_raw": raw,
                                   "iso": value, "reconstructed_separator": rebuilt,
                                   "source": source, "bounds": bounds,
                                   "label": list(label), "rule": VERSION})
        for raw, source, bounds in readings:
            add(raw, source, bounds)
        valid_initial = {c["iso"] for c in candidates if c["role"] == role and c["iso"]}
        if role == "emission" and (not valid_initial or any(c.get("reconstructed_separator") for c in candidates if c["role"]==role)) and read_cell:
            bounds = (label[1]+label[3]+3, label[2]-5, min(label[1]+380,1600),
                      label[2]+label[4]+6)
            raw = read_cell(bounds)
            add(raw, "selective_crop", bounds)
    # Compatibility for old unlabeled layouts: only a unique strict header date,
    # and only when the page contains no date label of any role.
    if not labels:
        for word in flat:
            if cy(word) < 590:
                value, _ = parse_document_date(word[0])
                if value:
                    candidates.append({"role":"emission","raw":word[0],"iso":value,
                                       "source":"unlabeled_header","rule":VERSION})
    values = {role: sorted({c["iso"] for c in candidates if c["role"]==role and c["iso"]})
              for role in ("emission","departure","arrival","expiry")}
    emission = values["emission"]
    # The transport grid is not a source of issue dates. With a labeled Fecha
    # in the DTE header, two distinct local reads must agree on the cell value.
    if not emission and read_emission and len(emission_labels) == 1:
        label = emission_labels[0]
        _, x, y, _, height = label
        dispatch_field = any(x-10 < w[1] < x+145 and 12 < cy(w)-cy(label) < 42
                             and norm(w[0]).rstrip(".:") == "TRASLADO" for w in flat)
        if x > 500 and dispatch_field:
            rechecks = []
            for bounds in ((x-6, y-8, x+260, y+height+9), (x+136, y-8, x+244, y+height+9)):
                reading = read_emission(bounds)
                if not isinstance(reading, str):
                    continue
                found = re.findall(r"(?<!\d)\d{2}\s*[/'.-]\s*\d{2}\s*[/'.-]?\s*\d{4}(?!\d)", reading)
                parsed = [parse_document_date(raw, reconstruct=True) for raw in found]
                votes = {iso for iso, _ in parsed if iso}
                if len(votes) == 1:
                    rechecks.append(next(iter(votes)))
                for raw, (iso, rebuilt) in zip(found or [reading], parsed or [(None, False)]):
                    candidates.append({"role": "emission", "raw": raw, "reading_raw": reading,
                                       "iso": iso, "reconstructed_separator": rebuilt,
                                       "source": "local_emission_cell", "bounds": bounds,
                                       "label": list(label), "rule": VERSION})
            if len(rechecks) == 2:
                emission = sorted(set(rechecks))
            local_dates = {entry["iso"] for entry in candidates
                           if entry["source"] == "local_emission_cell" and entry["iso"]}
            if len(local_dates) > 1:
                emission = sorted(local_dates)
    transport_years = {v[:4] for role in ("departure","arrival") for v in values[role]}
    reconstructed = any(c.get("reconstructed_separator") for c in candidates if c["role"]=="emission")
    year_conflict = bool(len(emission)==1 and reconstructed and transport_years
                         and emission[0][:4] not in transport_years)
    chosen = emission[0] if len(emission)==1 and not year_conflict else None
    if chosen and any(c["source"] == "local_emission_cell" for c in candidates):
        # Preserve independently labeled transport values, including a different day.
        # Only restore the missing delimiter in a valid literal with the same year.
        for role in ("departure", "arrival"):
            if values[role]:
                continue
            for evidence in list(candidates):
                if evidence["role"] != role:
                    continue
                iso, rebuilt = parse_document_date(evidence["raw"], reconstruct=True)
                if iso and rebuilt and iso[:4] == chosen[:4]:
                    candidates.append(evidence | {"iso": iso, "reconstructed_separator": True,
                                                  "source": "labeled_transport_cell"})
                    values[role].append(iso)
            values[role] = sorted(set(values[role]))
    return {"date":chosen, "date_year_review_required":year_conflict,
            "date_emission_document":chosen,
            "date_departure_document":values["departure"][0] if len(values["departure"])==1 else None,
            "date_arrival_document":values["arrival"][0] if len(values["arrival"])==1 else None,
            "date_evidence":candidates, "date_document_conflict":len(emission)>1,
            "date_rule_version":VERSION}

