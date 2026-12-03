"""Conservative extraction from OCR words and page coordinates."""
from perfil import ISSUER
import datetime
import re
import unicodedata
from statistics import median
from material_categories import classify_material
from document_dates import date_fields
from document_rules import documentary_operations, emission_center
from observation_routes import corroborate_header, evaluate

from rules import (PATIOS, assess_ocr_quantity, corroborated_quantity, document_locations, documentary_material, location,
                   material_rule, material_text, movement_type, normalize_unit, normalized,
                   verified_quantity_from_crops)

def norm(t): return ''.join(c for c in unicodedata.normalize('NFD',t.upper()) if not unicodedata.combining(c))
def words(ws): return ' '.join(w[0] for w in sorted(ws,key=lambda w:w[1])).strip(' :;•')
def cx(w): return w[1]+w[3]/2
def cy(w): return w[2]+w[4]/2


def text_lines(tokens):
    """Read wrapped text by physical line, then by horizontal position."""
    rows = []
    for word in sorted(tokens, key=cy):
        if not rows or cy(word) - cy(rows[-1][0]) > 9:
            rows.append([])
        rows[-1].append(word)
    return [words(row) for row in rows]


def extract_header(lines, flat, read_cell=None, read_emission=None):
    """Read labeled fields independently of the materials table."""

    gdlist=[m[1] for l in lines if (m:=re.fullmatch(r'N[O0º°.:#”"’\x27]*\s*[:.]?\s*(\d{3,9})',norm(words(l)))) and cy(l[0])<650]
    gd=gdlist[0] if len(set(gdlist))==1 else None
    folio_top = min((cy(line[0]) for line in lines if gd and
                     re.fullmatch(r'N[O0º°.:#”"’\x27]*\s*[:.]?\s*' + gd, norm(words(line)))),
                    default=0)
    issuers = set()
    for line in lines:
        if cy(line[0]) >= folio_top:
            continue
        match = re.search(r'\bR\.?\s*U\.?\s*T\.?\s*:?\s*(\d{1,2}\.?\d{3}\.?\d{3}\s*-\s*[\dK])\b',
                          norm(words(line)))
        if match:
            issuers.add(re.sub(r'[^0-9K]', '', match[1]))
    issuer = next(iter(issuers)) if len(issuers) == 1 else None
    origin_pattern = r"(?:D[IL][RL][.]?)?(?:OR[IL][G6][EO]N|ONGEN)[:.]?"
    dest_pattern = r"(?:D[IL][RL][.]?)?(?:D[EO0][S8B]T[IL]NO|DESUNO|OOSTINO|DOSTINO)[:.]?"
    recipient_pattern = r"(?:SNTORJES\)?|S[EO]NOR(?:[({T]?(?:ES|AS|OS|0S|05|E5|A5)\)?)?)[:.]?"
    address_pattern = r"D[I1L]R[EO]CC[I1L][O0Ó6]N[:.]?"
    point_pattern = r"(?:PTO|PUNTO)[.,]?\s*(?:D[EO]\s*)?EM[IL1][S8][IL1][O0]N[:.]?"
    merged = []
    for line in lines:
        ordered = sorted(line, key=lambda word: word[1])
        for first, second in zip(ordered, ordered[1:]):
            joined = first[0] + second[0]
            if (first[1] < 500 and -1 <= second[1] - first[1] - first[3] < 20
                    and abs(cy(first) - cy(second)) < 9
                    and any(re.fullmatch(pattern, norm(joined))
                            for pattern in (origin_pattern, dest_pattern, recipient_pattern, address_pattern))):
                top, bottom = min(first[2], second[2]), max(first[2]+first[4], second[2]+second[4])
                merged.append((joined, first[1], top, second[1]+second[3]-first[1], bottom-top))
    # Windows OCR can put the label and value in different lines despite their
    # sharing one physical row. Recognize the entire point label first.
    for start in flat:
        if not re.fullmatch(r"(?:PTO|PUNTO)[.,]?", norm(start[0])) or cy(start) >= 720:
            continue
        following = sorted((w for w in flat if start[1]+start[3]-1 <= w[1]
                            and abs(cy(start)-cy(w)) < 9), key=lambda w: w[1])
        for count in (1, 2):
            parts = [start, *following[:count]]
            if len(parts) != count+1 or any(not -1 <= b[1]-a[1]-a[3] < 24
                                             for a,b in zip(parts,parts[1:])):
                continue
            label = " ".join(w[0] for w in parts)
            if re.fullmatch(point_pattern,norm(label)):
                merged.append((label,start[1],start[2],parts[-1][1]+parts[-1][3]-start[1],start[4]))
    flat = flat + merged
    def find(pattern): return [w for w in flat if re.fullmatch(pattern,norm(w[0]))]
    recipient_labels = [word for word in find(recipient_pattern) if word[1] < 500 and cy(word) < 720]
    recipient_top = min((cy(word) for word in recipient_labels), default=None)
    ambiguous_fields = set()
    field_readings = {}

    def field(pattern, side="L", prefix=None, reject_prefix=None, below=None, above=None, alphabetic=True, skip=()):
        readings = {}
        for label in sorted(find(pattern), key=cy):
            if label in skip:
                continue
            x = label[1]
            if (side == "R" and x < 500) or (side == "L" and x > 500) or cy(label) > 720:
                continue
            if (below is not None and cy(label) < below) or (above is not None and cy(label) >= above):
                continue
            row = [word for word in flat if abs(cy(word) - cy(label)) < 9]
            previous = [word for word in row if 0 <= x - word[1] - word[3] < 24]
            if pattern == dest_pattern:
                previous.extend(term for link in list(previous) if norm(link[0]) == "DE"
                                for term in row if 0 <= link[1] - term[1] - term[3] < 24)
            if reject_prefix and any(re.fullmatch(reject_prefix, norm(word[0])) for word in previous):
                continue
            if prefix and not any(re.fullmatch(prefix, norm(word[0])) for word in previous):
                continue
            end = x + label[3]
            limit = 760 if x <= 500 else 1600
            value = []
            for word in sorted(row, key=lambda word: word[1]):
                if not end - 2 < word[1] < limit:
                    continue
                if value and word[1] - end > 65:
                    break
                value.append(word)
                end = word[1] + word[3]
            if value:
                result = words(value).rstrip(" -")
                if re.search("[A-Z]" if alphabetic else "[A-Z0-9]", norm(result)):
                    readings[normalized(result)] = result
        field_readings[(pattern, prefix, reject_prefix)] = list(readings.values())
        if len(readings) > 1:
            ambiguous_fields.add(pattern)
        return next(iter(readings.values())) if len(readings) == 1 else None

    shipping_prefix = r"(?:PTO|PUNTO)[.:]?"
    origin = field(origin_pattern, "any")
    dest = field(dest_pattern, "any", reject_prefix=shipping_prefix)
    origin_readings = field_readings[(origin_pattern, None, None)]
    dest_readings = field_readings[(dest_pattern, None, shipping_prefix)]
    recipient = field(recipient_pattern)
    # Verified damaged label on the skewed Fiordos scan: the name is above the
    # label's center. A center-only match would select the next address line.
    if issuer == ISSUER:
        damaged = [w for w in recipient_labels if norm(w[0]) == "SNTORJES)"]
        if len(damaged) == 1:
            label = damaged[0]
            nearby = [w for w in flat if label[1]+label[3] < w[1] < 740
                      and -22 < cy(w)-cy(label) < 9]
            if nearby:
                top = min(cy(w) for w in nearby)
                name_row = [w for w in nearby if cy(w)-top < 12]
                recipient = words(name_row)
                recipient_top = median(cy(w) for w in name_row)
    section_start = recipient_top if recipient_top is not None else folio_top
    beneficiary = field(address_pattern, below=section_start)
    issuer_address = field(address_pattern, above=section_start)
    recipient_tax_id_raw = (field(r"R[.]?U[.]?T[.:]?", "R", below=recipient_top-12,
                                  above=recipient_top+24, alphabetic=False) if recipient_top else None)
    recipient_tax_id = (re.sub(r"[^0-9K]", "", norm(recipient_tax_id_raw))
                        if recipient_tax_id_raw else None)
    recipient_city = field(r"CIUDAD[:.]?", below=recipient_top)
    recipient_commune = field(r"COMUNA[:.]?", below=recipient_top)
    shipping = field(dest_pattern, "any", prefix=shipping_prefix)
    shipping_readings = field_readings[(dest_pattern, shipping_prefix, None)]
    point_labels = [w for w in find(point_pattern) if cy(w) < 720]
    emission = field(point_pattern, "any")
    point_crop = None
    point_reread = None
    if len(point_labels) == 1 and emission and read_cell:
        label = point_labels[0]
        candidates = sorted((w for w in flat if abs(cy(label)-cy(w)) < 9
                             and label[1]+label[3]-2 < w[1] < (760 if label[1] <= 500 else 1600)),
                            key=lambda w: w[1])
        values = []
        for word in candidates:
            if values and word[1]-values[-1][1]-values[-1][3] > 65:
                break
            if re.search(r"[A-Z0-9]", norm(word[0])):
                values.append(word)
        if values and re.search(r"\bC[EO]NTR[O0]\b", norm(emission)):
            point_crop = read_cell((values[0][1]-14, label[2]-9,
                                    values[-1][1]+values[-1][3]+48, label[2]+label[4]+13))
            point_crop = point_crop.strip(' :;•"') if isinstance(point_crop, str) else None
            if not emission_center(None, point_crop)[0]:
                point_reread = read_cell((values[0][1]-14, label[2]-10,
                                          values[-1][1]+values[-1][3]+48, label[2]+label[4]+4))
                point_reread = point_reread.strip(' :;•"') if isinstance(point_reread, str) else None
    if not point_labels:
        # Compatibility with layouts that only print "Emisión" for the location.
        bare = r"EM[IL1][S8][IL1][O0]N[:.]?"
        date_labels = [w for w in find(bare) if any(
            re.fullmatch(r"F[EOA]CHA[:.]?", norm(q[0])) and 0 < w[1]-q[1] < 150
            and abs(cy(w)-cy(q)) < 9 for q in flat)]
        emission = field(bare, "R", skip=date_labels)
    point_center, point_conflict = emission_center(
        emission, point_crop if emission_center(None, point_crop)[0] else point_reread)
    origins = {match[1].strip() for line in lines if cy(line[0]) > 720
               and (match := re.match(r"^ORIGEN(?:\s*[:.]\s*|\s+(?=CENTRO\b))([^;]+?)(?=\s*;?\s*DESTINO(?:\s*:|\s+))",
                                      words(line), re.I))}
    issuer_names = {words(line) for line in lines if 0 < cy(line[0]) < folio_top
                    and 240 < min(w[1] for w in line) < 780
                    and re.search(r"\b(?:SP\.?A\.?|S\.A\.|LTDA\.?|E\.?I\.?R\.?L\.?)$", norm(words(line)))}
    context = "\n".join(words(line) for line in sorted(lines, key=lambda line: cy(line[0])))
    if not shipping_readings:
        match = re.search(r"\b(?:PTO\.?|PUNTO)[ ]+(?:DE[ ]+)?D[EO][S8B]T[IL]NO[ ]*[:.][ ]*([^\n]+)", context, re.I)
        shipping = match[1].strip() if match else None
    if not shipping and not shipping_readings:
        # Some scans retain the value but lose the destination label.
        # Accept only one exact patio alias from the left-hand destination band.
        candidates = {location(words(line)): words(line) for line in lines
                      if line[0][1] < 500 and 565 <= cy(line[0]) <= 680
                      and location(words(line)) in PATIOS}
        if len(candidates) == 1:
            shipping = next(iter(candidates.values()))
    carrier = field(r"TRANSPORTISTA[:.]?")
    date_words = [w for w in flat if not any(w[1] >= label[1] and abs(cy(w)-cy(label)) < 9
                                           for label in point_labels)]
    dates = date_fields(date_words, norm, cy, read_cell, issuer, read_emission)
    date = dates["date"]
    tax_office = re.search(r"^S[.]?[IL1][.]?[IL1][.]?\s*[-•]\s*([^\n]+)$", context, re.I | re.M)
    issuer_city = None
    if tax_office:
        issuer_city = next((words(line) for line in lines
                            if folio_top < cy(line[0]) < folio_top + 100
                            and norm(words(line)) == norm(tax_office[1])), None)
    return {
        "gd": gd, "issuer": issuer, **dates, "origin_raw": origin, "dest_raw": dest,
        "shipping_dest_raw": shipping, "carrier": carrier, "beneficiary_address_raw": beneficiary,
        "recipient_raw": recipient, "recipient_address_raw": beneficiary,
        "recipient_name": recipient, "recipient_address": beneficiary,
        "origin_document": origin, "destination_document": dest or shipping,
        "recipient_tax_id_raw": recipient_tax_id_raw, "recipient_tax_id": recipient_tax_id,
        "recipient_conflict": recipient_pattern in ambiguous_fields,
        "destination_conflict": len(dest_readings) > 1 or len(shipping_readings) > 1,
        "documentary_location_readings": {"origin": origin_readings, "dest": dest_readings,
                                         "shipping": shipping_readings or ([shipping] if shipping else [])},
        "document_location_raw": dest or shipping, "recipient_city_raw": recipient_city,
        "recipient_commune_raw": recipient_commune, "issuer_address_raw": issuer_address,
        "emission_place_raw": emission, "emission_place_crop": point_crop,
        "emission_place_reread": point_reread,
        "emission_place_label_raw": point_labels[0][0] if len(point_labels) == 1 else None,
        "emission_center_candidate": point_center,
        "emission_place_conflict": point_conflict or point_pattern in ambiguous_fields,
        "origin_observation_raw": next(iter(origins)) if len(origins) == 1 else None,
        "origin_observation_conflict": len(origins) > 1,
        "issuer_name_raw": next(iter(issuer_names)) if len(issuer_names) == 1 else None,
        "issuer_city_raw": issuer_city,
        "issuer_tax_office_raw": tax_office[1] if tax_office else None,
    }, context


def extract_materials(flat, read_cell, read_region, read_document_cell=None):
    """Recover rows using coordinates for table headings, line anchors and cells."""
    flat = list(dict.fromkeys(flat))
    def find(pattern):
        return [word for word in flat if re.fullmatch(pattern, norm(word[0]))]

    qs = find(r'CANT(?:IDAD)?[.:]?')
    headers = []
    for heading in sorted(set(qs), key=lambda word: (cy(word), word[1])):
        if not any(abs(cy(heading) - cy(other)) <= 12 and abs(heading[1] - other[1]) <= 16
                   for other in headers):
            headers.append(heading)
    ps=find(r'PRODUCTO|DESCRIPCION')
    us=find(r'U[.,]?MED|U[.]|UNID[.]?|UNED|UNIDAD')
    materials=[]
    for q in headers:
        prod=next((w for w in ps if w[1]<q[1] and abs(cy(w)-cy(q))<16),None)
        if not prod: continue
        unit=next((w for w in us if prod[1]<w[1]<q[1] and abs(cy(w)-cy(q))<16),None)
        price=next((w for w in sorted(find(r'PRECIO'),key=cx) if w[1]>q[1] and abs(cy(w)-cy(q))<16),None)
        code=next((w for w in find(r'C[O0][D][I1TL][GA][O0]') if w[1]<prod[1] and abs(cy(w)-cy(q))<16),None)
        if not unit or not price or not code: continue
        # A second printed heading starts another table on the same page.
        boundaries = [cy(w) for w in flat if cy(w) > cy(q) + 12 and
                      (w in headers or norm(w[0]).strip(":") in {"TOTAL", "TIMBRE", "OBSERVACIONES"})]
        bottom = min(boundaries, default=float("inf"))
        right=price[1]
        unit_end = unit[1] + unit[3]
        if norm(unit[0]) == "U.":
            for suffix in find(r"MED(?:IDA)?[.]?"):
                if unit_end <= suffix[1] < q[1] and abs(cy(suffix)-cy(unit)) < 12:
                    unit_end = suffix[1] + suffix[3]
                    break
        left=(q[1]+unit_end)/2
        unit_left = unit[1] - 12
        codes=sorted([w for w in flat if code[1]-30<w[1]<code[1]+65 and cy(q)+12<cy(w)<bottom and re.fullmatch(r'\d{4,12}',w[0])],key=cy)
        qtywords = [w for w in flat if left < cx(w) < right and cy(q)+12 < cy(w) < bottom]
        readable_quantities = [cx(w) for w in qtywords if not assess_ocr_quantity(w[0])[1]]
        amount_x = median(readable_quantities) if readable_quantities else None
        anchors = [(cy(w), w[0], w[4], None) for w in codes]
        gaps = [cy(b) - cy(a) for a, b in zip(codes, codes[1:])]
        if read_region and len(gaps) >= 3 and max(gaps) > median(gaps) * 1.55:
            recovered = read_region((code[1]-35, cy(q)+12, code[1]+64, cy(codes[-1])+27))
            for line in recovered:
                for word in line:
                    y = cy(word)
                    if re.fullmatch(r"\d{4,12}", word[0]) and all(
                        abs(y - row_y) >= 15 for row_y, *_ in anchors
                    ):
                        anchors.append((y, None, word[4], word[0]))
        if anchors:
            for w in flat:
                y = cy(w)
                if (code[1]-30 < w[1] < code[1]+65 and cy(q)+12 < y < cy(codes[-1])+25
                        and re.fullmatch(r"[0-9AOILSZ]{4,12}", norm(w[0]))
                        and any(cy(a) > y-9 and cy(a) < y+9 and code[1]+70 <= a[1] < unit_left
                                and re.fullmatch(r"O[TVBR][A-Z]{2,4}", norm(a[0])) for a in flat)
                        and all(abs(y - line_y) >= 15 for line_y, *_ in anchors)):
                    anchors.append((y, None, w[4], None))
            for word in qtywords:
                y = cy(word)
                if not anchors[0][0] - 52 <= y <= cy(codes[-1]) + 52:
                    continue
                if any(abs(y - line_y) < 15 for line_y, *_ in anchors):
                    continue
                has_unit = any(unit_left <= cx(w) < left and abs(cy(w) - y) < 10
                               and normalize_unit(w[0]) for w in flat)
                has_material = any(code[1]+70 <= w[1] < unit[1]-12 and abs(cy(w) - y) < 11
                                   and re.search(r"[A-Za-z]", w[0]) for w in flat)
                if has_unit and has_material and re.fullmatch(r"\d[\d.,]*", word[0]):
                    anchors.append((y, None, word[4], None))
        anchors.sort(key=lambda item: item[0])
        skew = (cy(q)-cy(code)) / max(q[1]-code[1], 1)
        for i,(y, item_code, height, code_crop) in enumerate(anchors):
            ny = anchors[i+1][0] if i+1 < len(anchors) else y+70
            main = [a for a in flat if code[1]+70<=a[1]<unit[1]-12 and abs(cy(a)-y)<13]
            desc = words(main)
            # Continuations stop at the next table or footer, even after its last row.
            cont=[a for a in flat if code[1]+70<=a[1]<unit[1]-12 and y+13<=cy(a)<min(ny-10,y+65,bottom)]
            extra = " ".join(text_lines(cont))
            if extra and not re.search('TIMBRE|OBSERVACI|TOTAL|VERIFI|ENTREGA',norm(extra)):
                desc = ' '.join(filter(None,[desc,extra]))
            else:
                cont = []
            visual_lines = text_lines(main + cont)
            isolated_label = bool(len(visual_lines) > 1 and main and norm(visual_lines[0]) == "OTROS")
            unit_offset = skew * (cx(unit)-cx(code))
            qty_offset = skew * (cx(q)-cx(code))
            unit_txt=words([a for a in flat if unit_left<=cx(a)<left and abs(cy(a)-y-unit_offset)<10]) or None
            qty = [a for a in qtywords if abs(cy(a)-y-qty_offset) < 11]
            raw = " ".join(a[0] for a in sorted(qty, key=cx)) or None
            number, qty_issue = assess_ocr_quantity(raw, single_token=len(qty) == 1)
            qty_crop = unit_crop = desc_crop = None
            quantity_evidence = unit_evidence = None
            short_description = normalized(desc) in {"otros industrial", "otros industriales"}
            if read_cell and (qty_issue or not normalize_unit(unit_txt) or not item_code or not desc or short_description):
                margin = max(12, height * .75)
                upper = max(y - margin, (anchors[i-1][0]+y)/2 if i else cy(q)+10)
                lower = min(y + margin, (ny+y)/2)
                if qty_issue:
                    first_bounds = (left, upper+qty_offset, right, lower+qty_offset)
                    second_bounds = (left+(right-left)*.26, upper+qty_offset+2, right-6, lower+qty_offset+2)
                    qty_crop = read_cell(first_bounds)
                    missing_digits = not re.search(r"[\d.,]", raw or "")
                    if missing_digits or assess_ocr_quantity(qty_crop)[1]:
                        focused = read_cell(second_bounds)
                        attempts = [(first_bounds, qty_crop), (second_bounds, focused)]
                        if missing_digits and item_code:
                            good = [(bounds, value) for bounds, value in attempts
                                    if isinstance(value, str) and not assess_ocr_quantity(value)[1]]
                            if len(good) < 2 and amount_x is not None:
                                for radius, vertical in ((23, 15), (19, 10)):
                                    bounds = (max(left, amount_x-radius), y+qty_offset-vertical,
                                              min(right-6, amount_x+radius), y+qty_offset+vertical)
                                    value = read_cell(bounds)
                                    attempts.append((bounds, value))
                                    if isinstance(value, str) and not assess_ocr_quantity(value)[1]:
                                        good.append((bounds, value))
                            values = {assess_ocr_quantity(value)[0] for _, value in good}
                            if len(good) >= 2 and len(values) == 1:
                                proof = good[:2]
                                readings = [value for _, value in proof]
                                number = verified_quantity_from_crops(raw, readings)
                                qty_issue = None
                                quantity_evidence = {"readings": readings,
                                                     "bounds": [bounds for bounds, _ in proof],
                                                     "attempts": [[bounds, value if isinstance(value, str) else None]
                                                                  for bounds, value in attempts]}
                                focused = readings[0]
                        if focused and (not qty_crop or not assess_ocr_quantity(focused)[1]):
                            qty_crop = focused
                if not normalize_unit(unit_txt):
                    first_bounds = (unit_left, upper+unit_offset, left, lower+unit_offset)
                    unit_crop = read_cell(first_bounds)
                    if not normalize_unit(unit_crop):
                        legacy_bounds = (unit_left, upper, left, lower)
                        focused = read_cell(legacy_bounds)
                        if normalize_unit(focused):
                            unit_crop = focused
                            unit_evidence = {"reading": focused, "bounds": legacy_bounds, "method": "Windows OCR"}
                    if not normalize_unit(unit_crop) and read_document_cell and item_code:
                        windows = ((unit_left+(left-unit_left)*.13, upper+unit_offset, left, lower+unit_offset),
                                   (unit_left+(left-unit_left)*.25, max(upper-5,y-17), left, min(lower+5,y+17)))
                        for bounds in windows:
                            local_reading = read_document_cell(bounds)
                            if not isinstance(local_reading, str):
                                continue
                            # A scanned table border may be emitted as a non-Latin glyph.
                            token = re.sub(r"[^A-Za-z0-9³ ]+", " ", local_reading).strip()
                            if normalize_unit(token):
                                unit_crop = token
                                unit_evidence = {"reading": local_reading, "bounds": bounds,
                                                 "method": "Relectura local de unidad impresa"}
                                break
                if not item_code or not desc:
                    desc_crop = read_cell((code[1]+65, upper, unit_left-6, min(y+56, ny-9)))
                    if code_crop and not (desc_crop or desc):
                        continue
                elif short_description:
                    value = read_cell((code[1]+65, y+13, unit_left-6, min(y+45, ny-8)))
                    if isinstance(value, str) and re.search(r"\bresiduos? industriales?\b", normalized(value)):
                        desc_crop = value
            materials.append((item_code, code_crop, desc or None, desc_crop, raw, unit_txt,
                              number, qty_issue, qty_crop, unit_crop, quantity_evidence, unit_evidence, isolated_label))
    return materials


def extract_page(lines, doc, page, read_cell=None, read_region=None, read_emission=None, *, digital=False):
    lines = [line for line in lines if line]
    flat = [word for line in lines for word in line]
    header, context = extract_header(lines, flat, read_cell, read_emission)
    gd, date = header["gd"], header["date"]
    origin_ops, dest_ops, provider, excluded = document_locations(
        header["origin_raw"], header["dest_raw"], header["shipping_dest_raw"], context,
        issuer=header["issuer"], folio=gd, recipient=header["recipient_raw"],
        recipient_address=header["recipient_address_raw"],
        recipient_tax_id=header["recipient_tax_id"], recipient_conflict=header["recipient_conflict"],
        destination_conflict=header["destination_conflict"],
    )
    operations = documentary_operations(header, context, origin_ops, dest_ops, provider, excluded)
    operations = corroborate_header(header, operations, digital=digital)
    observation = evaluate(lines, header, operations, doc, page, digital=digital, reread=read_cell)
    if observation:
        operations["route_observation"] = observation
        operations["document_rule_version"] = observation["version"]
        observation["previous_conflict"] = operations.pop("documentary_route_conflict", None)
        if observation["state"] == "propuesta":
            final = observation["final"]
            origin, destination = final["origin"], final["dest"]
            control = origin if origin in PATIOS else destination if destination in PATIOS else None
            final.update(direction=movement_type(origin, destination, provider), control_patio=control)
            operations.update(origin=origin, dest=destination, control_patio=control,
                              origin_center=origin if origin not in PATIOS else None)
            operations.pop("route_review_reason", None)
        else:
            partial = observation.get("confirmed_endpoints", {})
            operations.update(origin=partial.get("origin"), dest=partial.get("dest"), control_patio=None,
                              excluded=bool(observation.get("excluded")),
                              route_review_reason=observation["reason"])
    origin_ops, dest_ops = operations.pop("origin"), operations.pop("dest")
    provider, excluded = operations.pop("recycling_provider"), operations.pop("excluded")
    header.update(operations)
    header["document_context_raw"] = context
    direction = movement_type(origin_ops, dest_ops, provider) if not excluded else None
    materials = extract_materials(flat, read_cell, read_region, read_emission)
    records = []
    page_issues=[]
    if not materials: page_issues.append('Sin filas recuperadas con estructura verificable; revisar la página completa')
    if not gd: page_issues.append('GD por verificar')
    if not date: page_issues.append('Fecha por verificar')
    if not origin_ops or not dest_ops: page_issues.append('Origen o destino por verificar')
    for idx,(code,code_crop,desc,desc_crop,qty,unit,number,qty_issue,qty_crop,unit_crop,
             quantity_evidence,unit_evidence,isolated_label) in enumerate(materials,1):
        issues=list(page_issues)
        original_description = desc_crop or desc
        from_ocr = not digital or bool(desc_crop)
        classification_description = material_text(original_description, from_ocr=from_ocr)
        material, normalization = documentary_material(original_description, code=code or code_crop,
                                                       isolated_label=isolated_label)
        description = material_text(material, from_ocr=from_ocr)
        if not description: issues.append('Material ilegible')
        if not code: issues.append('Código no confirmado en la lectura inicial. Cotejar la línea de material.')
        if qty_issue: issues.append(qty_issue)
        category, expected_unit = material_rule(classification_description)
        explicit_unit = normalize_unit(unit) or normalize_unit(unit_crop)
        classification = classify_material(
            description if normalization else classification_description,
            identified_row=bool(code and explicit_unit and number is not None and not qty_issue))
        category = classification.pop("category")
        unit_ops = explicit_unit or expected_unit
        unit_source = "Leída" if explicit_unit else "Inferida" if expected_unit else None
        if not unit_ops: issues.append('Unidad ausente o ilegible. Cotejar con la guía.')
        if expected_unit and explicit_unit and expected_unit != explicit_unit:
            issues.append(f'Unidad documental {explicit_unit} difiere de la regla {expected_unit}.')
        if excluded: issues.append('Base Melinka queda fuera del proyecto.')
        elif not origin_ops or not dest_ops: issues.append('Recorrido por confirmar')
        verified_reading = corroborated_quantity(qty, qty_crop) if qty_issue else number
        amount = float(verified_reading) if verified_reading is not None else None
        provenance = {"desc_normalizacion": normalization} if normalization else {}
        records.append(dict(doc=doc,page=page,i=idx,code=code or code_crop,code_crop=code_crop,
                            desc=description,desc_raw=desc,desc_crop=desc_crop,desc_documental=original_description,
                            qty=qty,qty_crop=qty_crop,quantity_evidence=quantity_evidence,
                            unit=unit_ops,unit_raw=unit,unit_crop=unit_crop,unit_evidence=unit_evidence,
                            unit_source=unit_source,category=category,origin=origin_ops,dest=dest_ops,
                            operational_origin=origin_ops,operational_destination=dest_ops,
                            recycling_provider=provider,excluded=excluded,signed=amount,
                            issues=issues,direction=direction,qty_issue=qty_issue,
                            category_source="Catálogo", **provenance, **classification, **header))
    summary = ([f'GD leída: {gd}'] if gd else []) + page_issues
    return records, ' | '.join(summary) or 'Extracción preliminar'


def reliable_digital_page(lines, records):
    """Require complete header and column evidence before bypassing OCR."""
    if not records or any(not all(row.get(field) for field in
                                  ("gd", "issuer", "date", "origin_raw", "document_location_raw", "desc", "code"))
                          or row.get("qty_issue") or row.get("unit_source") != "Leída"
                          or row.get("signed") is None for row in records):
        return False
    flat = list(dict.fromkeys(word for line in lines for word in line))
    expected = 0
    for quantity in (word for word in flat if norm(word[0]) == "CANTIDAD"):
        code = next((word for word in flat if norm(word[0]) == "CODIGO"
                     and word[1] < quantity[1] and abs(cy(word) - cy(quantity)) < 16), None)
        price = next((word for word in flat if norm(word[0]) == "PRECIO"
                      and word[1] > quantity[1] and abs(cy(word) - cy(quantity)) < 16), None)
        if code is None or price is None:
            return False
        footer = min((cy(word) for word in flat if cy(word) > cy(quantity) + 20
                      and norm(word[0]) in {"RUTA", "TIMBRE", "TOTAL", "OBSERVACIONES", "CANTIDAD"}), default=float("inf"))
        codes = [word for word in flat if code[1] - 30 < word[1] < code[1] + 65
                 and cy(quantity) + 12 < cy(word) < footer and re.fullmatch(r"\d{4,12}", word[0])]
        quantities = [word for word in flat if quantity[1] < cx(word) < price[1]
                      and cy(quantity) + 12 < cy(word) < footer and re.fullmatch(r"\d[\d.,]*", word[0])]
        if not codes or len(codes) != len(quantities):
            return False
        expected += len(codes)
    return expected == len(records)
