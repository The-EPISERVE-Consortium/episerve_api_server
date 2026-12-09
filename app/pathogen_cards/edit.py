"""Changes to a pathogen card, as pure functions on the documents (no I/O).

A card is two JSON documents: the card itself (spec ``pathogen-card``) and its metadata record
(spec ``fdo``). Every operation here changes them in place and returns the ids of the records it
touched. :func:`finish` then applies the rules every change must follow:

- a new record, or a record whose content changed, is ``unchecked``;
- a card with an unchecked record that is not excluded is a ``draft``;
- ``card_version`` goes up: the minor number when records were added, the patch number otherwise;
- ``kernel.modified`` of the metadata record is the time of the change.

The rules are the ones of the playbook "How to create and maintain a pathogen card".
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone

from episerve_specs import pathogen_card_qid, schema_url

CARD_FILE = "pathogen-card.json"
CONFORMS_TO = schema_url("pathogen-card", "1")
FDO_CONFORMS_TO = schema_url("fdo", "1")
FIRST_VERSION = "0.1.0"

# What PATCH /pathogen-cards/{qid} may change: fields of the card and of the FDO's profile.
HEADER_CARD_FIELDS = ("pathogen", "diseases", "notes")
HEADER_PROFILE_FIELDS = ("display_name", "description", "license")
# What PATCH …/records/{id} must not change: the server owns these.
SERVER_RECORD_FIELDS = ("id", "review")

_ID = re.compile(r"^ev-(\d+)$")
_VERSION = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")


MAX_RECORDS_PER_REQUEST = 500


class EditError(ValueError):
    """The change cannot be applied (HTTP 422)."""


class NotFound(LookupError):
    """A record or subtype the request names does not exist (HTTP 404)."""


class Conflict(Exception):
    """The card changed since the version the request was based on (HTTP 409)."""


@dataclass
class Change:
    """What an operation did; :func:`finish` turns it into the bookkeeping."""
    operation: str
    records: list[str] = field(default_factory=list)   # ids of the records added or changed
    added: bool = False                                  # records were added: minor version
    review_only: bool = False                            # only review marks: no new version
    status: str | None = None                            # the status the operation asks for
    note: str = ""                                       # added to the commit message, e.g. a reason


# --- helpers ---

def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def records(document: dict) -> list[dict]:
    value = document.get("records")
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def find_record(document: dict, record_id: str) -> dict:
    for record in records(document):
        if record.get("id") == record_id:
            return record
    raise NotFound(f"The card has no record '{record_id}'.")


def content(record: dict) -> dict:
    """The record without its review mark: what a reviewer compares with the source."""
    return {k: v for k, v in record.items() if k != "review"}


def next_id(document: dict) -> str:
    """One more than the highest ``ev-NNNN`` of the card; ids of excluded records count too."""
    numbers = [int(m.group(1)) for r in records(document) if (m := _ID.match(str(r.get("id", ""))))]
    width = max([4] + [len(m.group(1)) for r in records(document) if (m := _ID.match(str(r.get("id", ""))))])
    return f"ev-{(max(numbers) if numbers else 0) + 1:0{width}d}"


def status(document: dict) -> str:
    return "published" if _dict(document.get("card")).get("status") == "published" else "draft"


def set_aside(record: dict) -> bool:
    """Excluded or superseded: the record stays in the card but is not used."""
    return bool(record.get("excluded_reason") or record.get("superseded_by"))


def unchecked(document: dict) -> list[str]:
    """Ids of the records that are unchecked and in use: they keep a card from being published."""
    return [str(r.get("id")) for r in records(document)
            if not set_aside(r) and r.get("review") != "checked"]


def merge_patch(target, patch):
    """RFC 7386 JSON merge patch: objects are merged, ``null`` removes a key, anything else replaces."""
    if not isinstance(patch, dict):
        return copy.deepcopy(patch)
    result = dict(target) if isinstance(target, dict) else {}
    for key, value in patch.items():
        if value is None:
            result.pop(key, None)
        else:
            result[key] = merge_patch(result.get(key), value)
    return result


def bump(version: str | None, *, minor: bool) -> str:
    match = _VERSION.match(version or "")
    if not match:
        return FIRST_VERSION
    major, mid, patch = (int(g) for g in match.groups())
    return f"{major}.{mid + 1}.0" if minor else f"{major}.{mid}.{patch + 1}"


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _subtype_ids(document: dict) -> list[str]:
    value = document.get("subtypes")
    return [s.get("id") for s in value if isinstance(s, dict)] if isinstance(value, list) else []


def _new_record(record, record_id: str) -> dict:
    if not isinstance(record, dict):
        raise EditError("A record must be a JSON object.")
    new = {"id": record_id, **{k: copy.deepcopy(v) for k, v in record.items() if k not in SERVER_RECORD_FIELDS}}
    new["review"] = "unchecked"
    return new


# --- operations ---

def add_records(document: dict, new_records) -> Change:
    """Append records; the server numbers them and sets them to unchecked (ids in the request are ignored)."""
    items = new_records if isinstance(new_records, list) else [new_records]
    if not items:
        raise EditError("No records to add.")
    if len(items) > MAX_RECORDS_PER_REQUEST:
        raise EditError(f"At most {MAX_RECORDS_PER_REQUEST} records can be added in one request.")
    if not isinstance(document.get("records"), list):
        document["records"] = []
    ids = []
    for record in items:
        record_id = next_id(document)
        document["records"].append(_new_record(record, record_id))
        ids.append(record_id)
    return Change("add", ids, added=True)


def update_record(document: dict, record_id: str, patch) -> Change:
    """Merge a patch into one record; a record whose content changed becomes unchecked."""
    if not isinstance(patch, dict) or not patch:
        raise EditError("The patch must be a non-empty JSON object.")
    forbidden = [k for k in SERVER_RECORD_FIELDS if k in patch]
    if forbidden:
        raise EditError(f"{', '.join(forbidden)} cannot be patched; use the review command for review.")
    record = find_record(document, record_id)
    merged = merge_patch(record, patch)
    if content(merged) == content(record):
        return Change("update", [])
    merged["review"] = "unchecked"
    record.clear()
    record.update(merged)
    return Change("update", [record_id])


def exclude(document: dict, record_id: str, reason: str) -> Change:
    """Mark a record as not to be used. Records are never deleted."""
    if not isinstance(reason, str) or not reason.strip():
        raise EditError("Say why the record is excluded.")
    record = find_record(document, record_id)
    if record.get("excluded_reason") == reason.strip():
        return Change("exclude", [])
    record["excluded_reason"] = reason.strip()
    record.pop("superseded_by", None)                 # a record is either excluded or superseded
    return Change("exclude", [record_id], note=reason.strip())


def supersede(document: dict, record_id: str, by: str) -> Change:
    """Mark a record as replaced by another record with the same estimate from the same data.

    The record stays in the card and keeps its review mark; like an excluded record it is not
    used. Whether ``by`` is a used record of the same parameter is checked by the validation.
    """
    if not isinstance(by, str) or not by.strip():
        raise EditError("Name the record that replaces this one.")
    by = by.strip()
    record = find_record(document, record_id)
    find_record(document, by)
    if record.get("superseded_by") == by:
        return Change("supersede", [])
    record["superseded_by"] = by
    record.pop("excluded_reason", None)
    return Change("supersede", [record_id], note=f"superseded by {by}")


def include(document: dict, record_id: str) -> Change:
    """Use an excluded or superseded record again; it becomes unchecked, because it has to be looked at again."""
    record = find_record(document, record_id)
    if not set_aside(record):
        return Change("include", [])
    record.pop("excluded_reason", None)
    record.pop("superseded_by", None)
    record["review"] = "unchecked"
    return Change("include", [record_id])


def review(document: dict, record_ids, result: str = "checked") -> Change:
    """Set the review mark of records (``checked`` or ``unchecked``)."""
    if result not in ("checked", "unchecked"):
        raise EditError("result must be 'checked' or 'unchecked'.")
    if not isinstance(record_ids, list) or not record_ids:
        raise EditError("Name at least one record.")
    targets = [find_record(document, str(i)) for i in record_ids]
    changed = []
    for record in targets:
        if record.get("review") != result:
            record["review"] = result
            changed.append(record["id"])
    return Change("review", changed, review_only=True)


def update_header(document: dict, fdo: dict, fields) -> Change:
    """Change the card's pathogen, diseases or notes, or the FDO's display name, description or licence."""
    if not isinstance(fields, dict) or not fields:
        raise EditError("Send at least one field.")
    allowed = HEADER_CARD_FIELDS + HEADER_PROFILE_FIELDS
    unknown = sorted(set(fields) - set(allowed))
    if unknown:
        raise EditError(f"Unknown field(s): {', '.join(unknown)}. Allowed: {', '.join(allowed)}. "
                        "Records, subtypes and the status have their own commands.")
    before = copy.deepcopy((document, fdo))
    profile = fdo.setdefault("profile", {})
    for key, value in fields.items():
        target = document if key in HEADER_CARD_FIELDS else profile
        if value is None:
            target.pop(key, None)
        else:
            target[key] = copy.deepcopy(value)
    return Change("update-card", ["card"] if (document, fdo) != before else [])


def add_subtype(document: dict, subtype_id: str, name: str) -> Change:
    if not isinstance(subtype_id, str) or not subtype_id.strip() or not isinstance(name, str) or not name.strip():
        raise EditError("A subtype needs an id and a name.")
    if subtype_id in _subtype_ids(document):
        raise EditError(f"The card has a subtype '{subtype_id}' already.")
    if not isinstance(document.get("subtypes"), list):
        document["subtypes"] = []
    document["subtypes"].append({"id": subtype_id.strip(), "name": name.strip()})
    return Change("add-subtype", ["subtypes"])


def rename_subtype(document: dict, subtype_id: str, name: str) -> Change:
    """Change a subtype's name. Its id never changes: records and users refer to it."""
    if not isinstance(name, str) or not name.strip():
        raise EditError("A subtype needs a name.")
    for subtype in document.get("subtypes") or []:
        if isinstance(subtype, dict) and subtype.get("id") == subtype_id:
            if subtype.get("name") == name.strip():
                return Change("rename-subtype", [])
            subtype["name"] = name.strip()
            return Change("rename-subtype", ["subtypes"])
    raise NotFound(f"The card has no subtype '{subtype_id}'.")


def remove_subtype(document: dict, subtype_id: str) -> Change:
    """Remove a subtype that no record uses."""
    if subtype_id not in _subtype_ids(document):
        raise NotFound(f"The card has no subtype '{subtype_id}'.")
    users = [str(r.get("id")) for r in records(document) if r.get("subtype") == subtype_id]
    if users:
        raise EditError(f"Records use the subtype '{subtype_id}': {', '.join(users[:10])}"
                        f"{' …' if len(users) > 10 else ''}.")
    document["subtypes"] = [s for s in document["subtypes"] if not (isinstance(s, dict) and s.get("id") == subtype_id)]
    return Change("remove-subtype", ["subtypes"])


def publish(document: dict) -> Change:
    """Release the card for use; refused while a record that is not excluded is unchecked."""
    open_records = unchecked(document)
    if open_records:
        raise EditError(f"{len(open_records)} record(s) are unchecked: {', '.join(open_records[:10])}"
                        f"{' …' if len(open_records) > 10 else ''}. Check, exclude or supersede them first.")
    if status(document) == "published":
        return Change("publish", [])
    return Change("publish", ["card"], status="published")


def withdraw(document: dict, reason: str) -> Change:
    """Set a published card back to draft, e.g. when an error was found; the reason goes into the history."""
    if not isinstance(reason, str) or not reason.strip():
        raise EditError("Say why the card is withdrawn.")
    if status(document) == "draft":
        return Change("withdraw", [])
    return Change("withdraw", ["card"], status="draft", note=reason.strip())


def replace(stored: dict, new) -> tuple[dict, Change]:
    """Take a whole edited card, compared with the stored one record by record.

    Returns the document to store. Records missing from ``new`` are refused (exclude them
    instead); records without an id or with an unknown id are new; records whose content
    changed become unchecked; review marks, ``card`` (status, version) and ``conformsTo``
    of the upload are ignored.
    """
    if not isinstance(new, dict):
        raise EditError("The card must be a JSON object.")
    if not isinstance(new.get("records"), list):
        raise EditError("The card has no list of records.")
    old = {r.get("id"): r for r in records(stored)}
    seen = [r.get("id") for r in new["records"] if isinstance(r, dict) and r.get("id") in old]
    duplicates = sorted({i for i in seen if seen.count(i) > 1})
    if duplicates:
        raise EditError(f"Duplicate record ids: {', '.join(duplicates)}.")
    missing = [i for i in old if i not in seen]
    if missing:
        raise EditError(f"Records are missing: {', '.join(missing[:10])}{' …' if len(missing) > 10 else ''}. "
                        "Records are not deleted; exclude them instead.")
    result = {k: copy.deepcopy(v) for k, v in new.items() if k not in ("card", "conformsTo", "records")}
    result = {"conformsTo": stored.get("conformsTo", CONFORMS_TO), "card": copy.deepcopy(_dict(stored.get("card"))),
              **result, "records": []}
    added, changed = [], []
    for record in new["records"]:
        if not isinstance(record, dict):
            raise EditError("A record must be a JSON object.")
        previous = old.get(record.get("id"))
        if previous is None:
            record_id = _next_free(stored, result)
            result["records"].append(_new_record(record, record_id))
            added.append(record_id)
            continue
        kept = {k: copy.deepcopy(v) for k, v in record.items() if k != "review"}
        if content(kept) == content(previous):
            kept["review"] = previous.get("review", "unchecked")
        else:
            kept["review"] = "unchecked"
            changed.append(kept["id"])
        result["records"].append(kept)
    header_changed = {k: v for k, v in result.items() if k != "records"} != \
        {k: v for k, v in stored.items() if k != "records"}
    touched = added + changed + (["card"] if header_changed else [])
    return result, Change("replace", touched, added=bool(added))


def _next_free(stored: dict, result: dict) -> str:
    """The next id that is free in both the stored card and the card being built."""
    a, b = next_id(stored), next_id(result)
    return max(a, b, key=lambda i: int(_ID.match(i).group(1)))


# --- bookkeeping ---

def finish(document: dict, fdo: dict, change: Change, at: str | None = None) -> str | None:
    """Apply the rules after a change that touched something. Returns the status change, e.g. ``published -> draft``."""
    if not change.records:
        return None
    meta = document.setdefault("card", {})
    before = status(document)
    if change.status:
        meta["status"] = change.status
    elif unchecked(document):
        meta["status"] = "draft"
    if not change.review_only:
        meta["card_version"] = bump(meta.get("card_version"), minor=change.added)
    fdo.setdefault("kernel", {})["modified"] = at or now()
    after = status(document)
    return f"{before} -> {after}" if before != after else None


def card_component() -> dict:
    """The card's entry in the FDO's ``fdo:hasComponent``, naming the pathogen-card spec it follows."""
    return {"@id": f"components/{CARD_FILE}", "componentId": CARD_FILE, "mediaType": "application/json",
            "conformsTo": CONFORMS_TO}


def name_card_spec(fdo: dict) -> None:
    """Let the card's component entry name the pathogen-card spec (records written before it did not)."""
    for component in _dict(fdo.get("kernel")).get("fdo:hasComponent") or []:
        if isinstance(component, dict) and component.get("componentId") == CARD_FILE:
            component["conformsTo"] = CONFORMS_TO


def new_card(name: str, display_name: str, description: str, license_id: str, card: dict,
             at: str | None = None) -> tuple[str, dict, dict, Change]:
    """A new card and its FDO: QID from the name, draft, version 0.1.0, every record numbered and unchecked."""
    for label, value in (("name", name), ("display_name", display_name), ("license", license_id)):
        if not isinstance(value, str) or not value.strip():
            raise EditError(f"{label} is required.")
    if not name.startswith("pathogen-card-") or name != name.lower() or " " in name:
        raise EditError("The name is 'pathogen-card-' followed by the pathogen in lower case with hyphens.")
    if not isinstance(card, dict):
        raise EditError("card must be a JSON object.")
    new_records = card.get("records")
    if not isinstance(new_records, list) or not new_records:
        raise EditError("A card needs at least one record.")
    qid = pathogen_card_qid(name)
    at = at or now()
    document = {"conformsTo": CONFORMS_TO, "card": {"card_version": FIRST_VERSION, "status": "draft"},
                **{k: copy.deepcopy(v) for k, v in card.items() if k not in ("conformsTo", "card", "records")},
                "records": []}
    ids = add_records(document, new_records).records
    fdo = {
        "@context": ["https://w3id.org/fdo/context/v1",
                     {"schema": "https://schema.org/", "prov": "http://www.w3.org/ns/prov#",
                      "fdo": "https://w3id.org/fdo/vocabulary/"}],
        "@id": qid,
        "@type": "DigitalObject",
        "conformsTo": FDO_CONFORMS_TO,
        "kernel": {
            "@id": qid, "digitalObjectType": "https://schema.org/Dataset", "primaryIdentifier": qid,
            "kernelVersion": "v1", "immutable": False, "modified": at,
            "fdo:hasComponent": [card_component()],
        },
        "profile": {
            "@context": "https://schema.org/", "@type": "Dataset", "@id": qid, "name": name,
            "display_name": display_name.strip(), "description": (description or "").strip(),
            "additionalType": "pathogen-card", "license": license_id.strip(), "accessRights": "open",
        },
        "provenance": {"prov:generatedAtTime": at, "prov:wasAttributedTo": "EPISERVE Consortium"},
    }
    return qid, document, fdo, Change("create", ids, added=True)
