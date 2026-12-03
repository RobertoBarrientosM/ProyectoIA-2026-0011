"""Scope and evidence for review confirmations; no OCR or export changes."""
import hashlib
import json

HEADER_FIELDS = ("date", "origin", "dest", "carrier")


def header_snapshot(data):
    return {field: data.get(field) for field in HEADER_FIELDS}


def header_review_context(lot, guide, versions):
    return {"lot": lot, "guide": list(guide),
            "versions": {str(rid): version for rid, version in sorted(versions.items())}}


def header_confirmation_valid(data, lot, guide):
    if not (data.get("header_confirmed_at") and data.get("header_confirmed_by")):
        return False
    # Old persisted row confirmations remain valid for that stored folio. New
    # uploads do not carry these stamps. Edits and reopening invalidate them.
    if "header_confirmed_scope" not in data and "header_confirmed_snapshot" not in data:
        return bool(guide[0] == "gd" and str(data.get("gd") or "").lstrip("0") == guide[1]
                    and (len(guide) < 3 or data.get("issuer") == guide[2]))
    return (data.get("header_confirmed_scope") == {"lot": lot, "guide": list(guide)}
            and data.get("header_confirmed_snapshot") == header_snapshot(data))


def header_widget_key(lot, guide, versions, values):
    context = header_review_context(lot, guide, versions) | {"values": values}
    digest = hashlib.sha256(json.dumps(context, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return "header-check-" + digest


def manual_date_valid(data):
    confirmation = data.get("date_confirmation") or {}
    source = confirmation.get("source") or {}
    return bool(confirmation.get("mode") == "manual" and confirmation.get("actor")
                and confirmation.get("at") and confirmation.get("evidence")
                and confirmation.get("value") == data.get("date")
                and source.get("page_id") is not None and source.get("file")
                and source.get("page") is not None
                and data.get("doc", source.get("file")) == source.get("file")
                and data.get("page", source.get("page")) == source.get("page"))


def manual_emission_required(data):
    return bool(data.get("date_rule_version") and not data.get("date_emission_document")
                and not manual_date_valid(data))

