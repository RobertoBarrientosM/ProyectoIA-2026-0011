"""Versioned lookup for names printed in the supplied center catalog."""
import hashlib
import json
import re
from dataclasses import dataclass
from difflib import get_close_matches
from functools import lru_cache

from rules import ALIASES, PATIOS, dispatch_location, normalized, review_location

from perfil import PROFILE, SETTINGS
SOURCE = PROFILE / "centros.md"
ALIASES_FILE = PROFILE / "centros_alias.json"
SHA256 = SETTINGS["centros_sha256"]
HABITUAL_FILE = PROFILE / "centros_patios.json"
VERSION = "2026.11.24.v0.8"
SHORT_PATIOS = {normalized(name).removeprefix("patio "): name for name in PATIOS}
PATIO_KEYS = set(ALIASES) | set(SHORT_PATIOS) | {"base aysen", "patio alvarez rancagua rancagua", "patio alvarez rancagua",
    "patio cardonaupto montt puerto montt", "puerto cisne patio la voz puerto montt",
    "puerto cisne patio lavoz puerto montt"}


@dataclass(frozen=True)
class Center:
    id: str
    source_name: str
    line: int

    @property
    def name(self):
        return " ".join(self.source_name.split())

    def evidence(self):
        return {"id": self.id, "kind": "centro", "name": "Centro " + self.name,
                "source_name": self.source_name, "line": self.line}


class CenterCatalog:
    def __init__(self, centers, aliases, sha, associations=()):
        self.centers = tuple(centers)
        self.sha256 = sha
        self.by_key = {normalized(center.name): center for center in centers}
        self.aliases = {}
        ids = {center.id: center for center in centers}
        for item in aliases:
            if (not isinstance(item, dict) or not isinstance(item.get("alias"), str)
                    or not normalized(item["alias"]) or not isinstance(item.get("center_id"), str)
                    or item["center_id"] not in ids or not isinstance(item.get("evidence"), str)
                    or not item["evidence"].strip()):
                raise ValueError("Cada alias de centro requiere una identidad válida y evidencia.")
            key = normalized(item["alias"])
            self.aliases.setdefault(key, []).append((ids[item["center_id"]], item["evidence"]))

        self.associations = {}
        for item in associations:
            if not isinstance(item, dict):
                raise ValueError("Cada asociación debe ser un objeto.")
            center_id = item.get("centro_id")
            status, patio, source = item.get("estado"), item.get("patio"), item.get("fuente")
            if (not isinstance(center_id, str) or center_id not in ids or center_id in self.associations
                    or status not in ("confirmada", "no confirmada")
                    or (status == "confirmada" and (patio not in tuple(PATIOS)
                        or not isinstance(source, str) or not source.strip()))
                    or (status == "no confirmada" and patio is not None)
                    or (source is not None and not isinstance(source, str))):
                raise ValueError("Asociación centro–patio inválida, duplicada o sin evidencia.")
            self.associations[center_id] = {"estado": status, "patio": patio, "fuente": source}

    def habitual(self, center_id):
        return self.associations.get(center_id, {"estado": "no confirmada", "patio": None, "fuente": None})

    def resolve(self, value, *, issuer=None, field=None):
        raw = value or ""
        key = normalized(raw)
        proposed = dispatch_location(raw, issuer, field)
        patio = review_location(proposed)
        keys = [key]
        name = re.sub(r"^(?:aysen )?centr[o0] ", "", key)
        if name != key:
            keys.append(name)
        spaced = re.sub(r"(?<=[^\W\d_])(?=\d+$)", " ", name)
        if spaced != name:
            keys.append(spaced)
        matches = {}
        for lookup in keys:
            if center := self.by_key.get(lookup):
                matches[center.id] = center.evidence() | {"method": "exacta"}
            for center, evidence in self.aliases.get(lookup, ()):
                matches.setdefault(center.id, center.evidence() | {"method": "alias cotejado", "alias_evidence": evidence})
        if patio not in PATIOS and field in ("origin", "dest"):
            patio = SHORT_PATIOS.get(key)
        if patio in PATIOS:
            matches[patio] = {"id": normalized(patio), "kind": "patio", "name": patio,
                              "method": "exacta" if normalized(patio) == key else "alias cotejado",
                              "alias_evidence": "Homologación de patios vigente"}
        reserved_collision = any(lookup in PATIO_KEYS for lookup in keys) and any(
            item["kind"] == "centro" for item in matches.values())
        result = {"raw": raw, "candidates": list(matches.values())}
        if len(matches) > 1 or reserved_collision:
            return result | {"method": "ambiguo", "reason": "Clave compartida entre ubicaciones o alias"}
        if len(matches) == 1:
            return result | next(iter(matches.values()))
        if not key:
            return result | {"method": "desconocido"}
        search = keys[-1]
        family = [candidate for candidate in self.by_key if candidate.startswith(search + " ")]
        similar = family or (get_close_matches(search, self.by_key, n=3, cutoff=.74) if len(search) >= 4 else [])
        return result | {"method": "ambiguo" if len(family) > 1 else "sugerencia OCR" if similar else "desconocido",
                         "candidates": [self.by_key[k].evidence() for k in similar[:8]]}

    def risky(self, endpoint):
        if endpoint.get("kind") != "centro":
            return False
        source = endpoint.get("source_name", "")
        key = normalized(source)
        return bool(re.search(r"\d|\(|\b(?:[ivxlcdm]{1,4}|sw|nw|se|ne|sur|norte|weste|este|entrada|costa [ensw])\b",
                              source.lower())
                    or any(key != candidate and f" {key} " in f" {candidate} " for candidate in self.by_key))


def read_catalog(path=SOURCE, aliases=ALIASES_FILE, habitual=HABITUAL_FILE):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    if digest != SHA256:
        raise ValueError("La huella del catálogo de centros no coincide con la fuente registrada.")
    lines = raw.decode("utf-8-sig").splitlines()
    if len(lines) < 2 or not re.fullmatch(r"\|\s*-{3,}\s*\|", lines[1]):
        raise ValueError("El catálogo de centros debe contener nombres y un separador.")
    centers = []
    keys = set()
    for line, value in enumerate(lines, 1):
        if line == 2:
            continue
        match = re.fullmatch(r"\|([^|]+)\|\s*", value)
        name = match[1].strip() if match else ""
        key = normalized(name)
        if not key or key in keys:
            raise ValueError(f"Nombre ausente o clave duplicada en la línea {line} del catálogo de centros.")
        keys.add(key)
        code = "centro-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:20]
        centers.append(Center(code, name, line))
    entries = json.loads(aliases.read_text(encoding="utf-8-sig"))
    if not isinstance(entries, list):
        raise ValueError("El registro de alias de centros debe ser una lista.")
    associations = json.loads(habitual.read_text(encoding="utf-8-sig")) if habitual.is_file() else []
    if not isinstance(associations, list):
        raise ValueError("El diccionario centro–patio debe ser una lista.")
    return CenterCatalog(centers, entries, digest, associations)


@lru_cache(maxsize=4)
def _load(_source_stamp, _alias_stamp, _habitual_stamp):
    return read_catalog()


def active_catalog():
    habitual_stamp = HABITUAL_FILE.stat().st_mtime_ns if HABITUAL_FILE.is_file() else None
    return _load(SOURCE.stat().st_mtime_ns, ALIASES_FILE.stat().st_mtime_ns, habitual_stamp)

