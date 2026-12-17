"""What changed between two states of a card. Pathogen and scenario cards can share this.

The comparison is structural. Objects are compared field by field (``summary.mean``), lists and plain values as
a whole. Records are matched by their ``id``, which is never reused. The ``card`` header (status and version
number) is not content and is left out.
"""

from __future__ import annotations

from typing import Any

from app.card_releases import content_of

_MISSING = object()


def field_changes(old: Any, new: Any, path: str = "") -> list[dict]:
    """The fields that differ, each as ``{"field", "old", "new"}``; a side without the field has no such key."""
    if isinstance(old, dict) and (isinstance(new, dict) or new is _MISSING and path) \
            or isinstance(new, dict) and old is _MISSING and path:
        a = old if isinstance(old, dict) else {}
        b = new if isinstance(new, dict) else {}
        if a or b:
            found = []
            for key in [*a, *(k for k in b if k not in a)]:
                found += field_changes(a.get(key, _MISSING), b.get(key, _MISSING), f"{path}.{key}" if path else key)
            return found
    if old is not _MISSING and new is not _MISSING and type(old) is type(new) and old == new:
        return []
    if isinstance(old, (int, float)) and isinstance(new, (int, float)) \
            and not isinstance(old, bool) and not isinstance(new, bool) and old == new:
        return []
    change = {"field": path}
    if old is not _MISSING:
        change["old"] = old
    if new is not _MISSING:
        change["new"] = new
    return [change]


def _records(card: dict) -> dict[str, dict]:
    records = card.get("records")
    return {r["id"]: r for r in (records if isinstance(records, list) else [])
            if isinstance(r, dict) and isinstance(r.get("id"), str)}


def _kind(old: dict, new: dict) -> str:
    for field, kind in (("superseded_by", "superseded"), ("excluded_reason", "excluded")):
        if new.get(field) and not old.get(field):
            return kind
    if any(old.get(f) and not new.get(f) for f in ("superseded_by", "excluded_reason")):
        return "included"
    return "changed"


def compare(old: dict, new: dict) -> dict:
    """``fields``: changes of the card outside its records. ``records``: added, removed and changed records."""
    before, after = _records(old), _records(new)
    records = []
    for record_id in sorted(before.keys() | after.keys()):
        a, b = before.get(record_id), after.get(record_id)
        if a is None:
            records.append({"id": record_id, "change": "added", "record": b})
        elif b is None:
            records.append({"id": record_id, "change": "removed", "record": a})
        elif changes := field_changes(a, b):
            about = {k: b[k] for k in ("parameter", "unit", "context") if k in b}
            records.append({"id": record_id, "change": _kind(a, b), "about": about, "fields": changes})
    header = [{k: v for k, v in content_of(c).items() if k != "records"} for c in (old, new)]
    return {"fields": field_changes(*header), "records": records}
