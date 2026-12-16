"""Create and change scenario cards: read the head, apply a change, validate, commit, start the sync.

Every write either commits a valid card or changes nothing. Valid means: the card follows the spec
``scenario-card``, its metadata record the spec ``fdo`` with ``profile.name`` = ``scenario-card-<scenario.id>``,
and a pinned pathogen card is in ``pathogen-cards`` at the pinned commit with the pinned SHA-256 and has
the records the scenario names (:func:`episerve_specs.check_scenario_pathogen_card`).

The server keeps these rules: the QID comes from the scenario's id, which never changes; a new card is a
draft; a change of its content makes it a draft again; versions are made by publishing and marked by
withdrawing (:mod:`app.card_releases`, the author decides, there is no review); a scenario is published only
if its pin names a published version of the pathogen card; the record's ``prov:wasDerivedFrom`` names the
pinned pathogen card.

Concurrent writes: one lock in this process (the API server runs one replica) and a check just before
the commit that nobody else (e.g. ``lakectl``) changed the card meanwhile. A request may name the
``base`` version it was prepared from: a change of the card since then is refused with :class:`Conflict`.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import threading
from dataclasses import dataclass

from episerve_specs import check_scenario_document, check_scenario_pathogen_card, scenario_card_qid, validate

from app import card_releases
from app.clients import prefect as prefect_client
from app.config import settings
from app.pathogen_cards import store as pathogen_store
from app.pathogen_cards.edit import Conflict, EditError, NotFound, now
from app.qid import check_free
from app.scenario_cards import store

log = logging.getLogger(__name__)

CONFORMS_TO = "https://api.episerve.zib.de/schemas/scenario-card/v1.json"
FDO_CONFORMS_TO = "https://api.episerve.zib.de/schemas/fdo/v1.json"
HEADER_FIELDS = ("display_name", "description", "license")
MAX_PDF_BYTES = 20 * 1024 * 1024

_lock = threading.Lock()


class Invalid(EditError):
    """The card would not be valid; nothing was written (HTTP 422)."""

    def __init__(self, issues: list[dict]):
        errors = [i for i in issues if i.get("severity") == "error"]
        super().__init__(f"The scenario card would be invalid ({len(errors)} error(s)); nothing was written.")
        self.issues = issues


@dataclass
class Change:
    operation: str
    note: str = ""
    document: bytes | None = None   # a PDF to store with the card
    remove_document: bool = False   # delete the stored PDF


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def status(card: dict) -> str:
    return "published" if _dict(card.get("card")).get("status") == "published" else "draft"


def _parse(data: bytes | None, what: str) -> dict:
    try:
        value = json.loads(data) if data is not None else None
    except (UnicodeDecodeError, json.JSONDecodeError):
        value = None
    if not isinstance(value, dict):
        raise EditError(f"The stored {what} is not a JSON object; fix it by hand first.")
    return value


def _load(qid: str, commit: str) -> tuple[dict, dict, bytes]:
    fdo_raw, card_raw = store.read_raw(qid, commit)
    if fdo_raw is None or card_raw is None:
        raise NotFound(f"There is no scenario card '{qid}'.")
    return _parse(card_raw, "card"), _parse(fdo_raw, "metadata record"), card_raw


def _scenario_id(card: dict) -> str:
    value = _dict(card.get("scenario")).get("id")
    if not isinstance(value, str) or not value:
        raise EditError("The card needs scenario.id; it gives the QID and never changes.")
    return value


def _pin(card: dict) -> dict | None:
    pin = _dict(_dict(card.get("pathogen")).get("card"))
    return pin if pin else None


# --- validation ---

def pinned_issues(card: dict) -> list[dict]:
    """The issues of checking the scenario against the pathogen card it pins, read from lakeFS at the pinned commit."""
    pin = _pin(card)
    if not pin:
        return []
    qid, commit, sha256 = pin.get("qid"), pin.get("commit"), pin.get("sha256")
    if not all(isinstance(v, str) for v in (qid, commit, sha256)):
        return []   # the schema reports it
    try:
        content = pathogen_store.read_raw(qid, commit)[1]
    except Exception as e:  # noqa: BLE001 -- an unknown commit or an unreachable lakeFS
        return [{"severity": "error", "path": "pathogen/card", "message": f"the pathogen card could not be read: {e}"}]
    if content is None:
        return [{"severity": "error", "path": "pathogen/card",
                 "message": f"{qid} is not in pathogen-cards at commit {commit[:12]}"}]
    actual = hashlib.sha256(content).hexdigest()
    if actual != sha256:
        return [{"severity": "error", "path": "pathogen/card/sha256",
                 "message": f"the card at that commit has checksum {actual}"}]
    try:
        pathogen_card = json.loads(content)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return [{"severity": "error", "path": "pathogen/card", "message": "the pinned card is not JSON"}]
    return [i.to_dict() for i in check_scenario_pathogen_card(card, _dict(pathogen_card))]


def _validate(card: dict, fdo: dict) -> tuple[bool, list[dict]]:
    issues = validate(card, spec="scenario-card").to_dict()["issues"]
    issues += [{**i, "path": f"fdo:{i.get('path', '')}"} for i in validate(fdo, spec="fdo").to_dict()["issues"]]
    scenario_id = _dict(card.get("scenario")).get("id")
    name = _dict(fdo.get("profile")).get("name")
    if isinstance(scenario_id, str) and name != f"scenario-card-{scenario_id}":
        issues.append({"severity": "error", "path": "fdo:profile/name",
                       "message": f"must be 'scenario-card-{scenario_id}' (from scenario.id)"})
    issues += pinned_issues(card)
    issues += [i.to_dict() for i in check_scenario_document(card, fdo)]
    issues.sort(key=lambda i: i.get("severity") != "error")
    return not any(i.get("severity") == "error" for i in issues), issues


# --- the documents ---

def _derived_from(fdo: dict, card: dict) -> None:
    """Name the pinned pathogen card in the record's provenance (the lineage reads it), or nothing."""
    provenance = fdo.setdefault("provenance", {})
    pin = _pin(card)
    if pin and isinstance(pin.get("qid"), str):
        provenance["prov:wasDerivedFrom"] = {"@id": pin["qid"].upper(), "schema:name": "pathogen-card.json",
                                             "schema:version": pin.get("commit")}
    else:
        provenance.pop("prov:wasDerivedFrom", None)


def _content(card) -> dict:
    """The card as the author sent it, without what the server sets."""
    if not isinstance(card, dict):
        raise EditError("card must be a JSON object.")
    return {k: copy.deepcopy(v) for k, v in card.items() if k not in ("conformsTo", "card")}


def new_card(display_name: str, description: str, license_id: str, card: dict,
             at: str | None = None) -> tuple[str, dict, dict]:
    """A new card and its record: QID from ``scenario-card-<scenario.id>``, a draft without a version."""
    for label, value in (("display_name", display_name), ("license", license_id)):
        if not isinstance(value, str) or not value.strip():
            raise EditError(f"{label} is required.")
    content = _content(card)
    name = f"scenario-card-{_scenario_id(content)}"
    qid = scenario_card_qid(name)
    at = at or now()
    document = {"conformsTo": CONFORMS_TO, "card": {"status": "draft"}, **content}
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
            "fdo:hasComponent": [{"@id": f"components/{store.CARD_FILE}", "componentId": store.CARD_FILE,
                                  "mediaType": "application/json", "conformsTo": CONFORMS_TO}],
        },
        "profile": {
            "@context": "https://schema.org/", "@type": "Dataset", "@id": qid, "name": name,
            "display_name": display_name.strip(), "description": (description or "").strip(),
            "additionalType": "scenario-card", "license": license_id.strip(), "accessRights": "open",
        },
        "provenance": {"prov:generatedAtTime": at, "prov:wasAttributedTo": "EPISERVE Consortium"},
    }
    _derived_from(fdo, document)
    return qid, document, fdo


def replace(card: dict, fdo: dict, new: dict) -> tuple[dict, Change]:
    """The card replaced by an edited copy; scenario.id, status and version stay the server's."""
    content = _content(new)
    if _scenario_id(content) != _scenario_id(card):
        raise EditError(f"scenario.id cannot change (it is '{_scenario_id(card)}'); a new scenario needs a new card.")
    document = {"conformsTo": CONFORMS_TO, "card": copy.deepcopy(_dict(card.get("card"))), **content}
    _derived_from(fdo, document)
    return document, Change("replace")


def update_header(fdo: dict, fields: dict) -> Change:
    """Change display_name, description or license of the catalog entry."""
    if not isinstance(fields, dict) or not fields:
        raise EditError("Give at least one of: " + ", ".join(HEADER_FIELDS) + ".")
    unknown = sorted(set(fields) - set(HEADER_FIELDS))
    if unknown:
        raise EditError(f"Unknown field(s) {', '.join(unknown)}; allowed: {', '.join(HEADER_FIELDS)}.")
    profile = fdo.setdefault("profile", {})
    for key, value in fields.items():
        if not isinstance(value, str) or (key != "description" and not value.strip()):
            raise EditError(f"{key} must be a non-empty text." if key != "description" else "description must be text.")
        profile[key] = value.strip()
    return Change("update")


def _components(fdo: dict) -> list:
    return fdo.setdefault("kernel", {}).setdefault("fdo:hasComponent", [])


def _drop_document_component(fdo: dict) -> None:
    kernel = fdo.setdefault("kernel", {})
    kernel["fdo:hasComponent"] = [c for c in _components(fdo)
                                  if not (isinstance(c, dict) and c.get("componentId") == store.DOCUMENT_FILE)]


def check_pdf(data: bytes) -> None:
    """EditError unless this is plausibly a PDF within the size limit. The content is not looked at further."""
    if not data:
        raise EditError("The PDF is empty.")
    if len(data) > MAX_PDF_BYTES:
        raise EditError(f"The PDF is {len(data) // (1024 * 1024)} MiB; the limit is {MAX_PDF_BYTES // (1024 * 1024)} MiB.")
    if not data.startswith(b"%PDF-"):
        raise EditError("This is not a PDF (it does not start with %PDF-).")


def attach_document(card: dict, fdo: dict, data: bytes, title: str | None) -> Change:
    """Store a PDF with the card and name it in the card and in the record; replaces the one there."""
    check_pdf(data)
    if title is not None and not title.strip():
        raise EditError("title must not be empty.")
    scenario = card.setdefault("scenario", {})
    entry = {"component": store.DOCUMENT_FILE}
    kept = _dict(scenario.get("document")).get("title")
    if title is not None or kept:
        entry["title"] = title.strip() if title is not None else kept
    scenario["document"] = entry
    _drop_document_component(fdo)
    _components(fdo).append({"@id": f"components/{store.DOCUMENT_FILE}", "componentId": store.DOCUMENT_FILE,
                             "mediaType": "application/pdf", "contentSize": len(data),
                             "sha256": hashlib.sha256(data).hexdigest()})
    return Change("document", document=data)


def remove_document(card: dict, fdo: dict) -> Change:
    if not _dict(_dict(card.get("scenario")).get("document")):
        raise EditError("The card has no PDF.")
    card["scenario"].pop("document")
    _drop_document_component(fdo)
    return Change("document-remove", remove_document=True)


def check_pin(card: dict) -> None:
    """EditError unless the pathogen card a scenario pins is a published version that is not withdrawn."""
    pin = _pin(card)
    if not pin:
        return
    qid, version = str(pin.get("qid", "")), pin.get("version")
    if not version:
        raise EditError(f"The pin of {qid} does not name a version. A scenario is published only on a published "
                        f"version of its pathogen card: pin one (episerve pathogen-card pin {qid}).")
    fdo_raw = pathogen_store.read_raw(qid, pathogen_store.head())[0]
    releases = card_releases.of(_parse(fdo_raw, "metadata record of the pathogen card")) if fdo_raw else []
    release = next((r for r in releases if r["version"] == version), None)
    if release is None:
        raise EditError(f"{qid} has no published version {version}.")
    if (release["commit"], release["sha256"]) != (pin.get("commit"), pin.get("sha256")):
        raise EditError(f"Version {version} of {qid} is at commit {release['commit']} with checksum "
                        f"{release['sha256']}; the pin names something else.")
    if release.get("withdrawn"):
        raise EditError(f"Version {version} of {qid} is withdrawn: {_dict(release['withdrawn']).get('reason', '')}")


# --- writing ---

def _start_sync() -> str:
    if not settings.prefect_api_url or not settings.prefect_scenario_card_sync_deployment:
        return "not configured"
    try:
        prefect_client.trigger_scenario_card_sync()
        return "started"
    except Exception as e:      # the commit stands; the hourly sync picks it up
        log.warning("Could not start the scenario card sync: %s", e)
        return "not started (the hourly sync will pick the change up)"


def _commit(qid: str, card: dict, fdo: dict, change: Change, user, card_raw_read: bytes | None) -> str:
    if store.read_raw(qid, store.head())[1] != card_raw_read:
        raise Conflict("The card was changed by someone else meanwhile. Try again.")
    message = f"{qid}: {change.operation}" + (f": {change.note}" if change.note else "") + f" ({user.name})"
    metadata = {"episerve_user": user.name, "episerve_user_id": str(user.id), "operation": change.operation}
    return store.write(qid, card, fdo, message, metadata, indent=store.indent_of(card_raw_read) if card_raw_read else 2,
                       document=change.document, remove_document=change.remove_document)


def _answer(qid, card, fdo, operation, version, status_changed, issues, dry_run, sync) -> dict:
    answer = {"qid": qid, "version": version, "card_version": _dict(card.get("card")).get("card_version", ""),
              "releases": card_releases.of(fdo),
              "status": status(card), "status_changed": status_changed, "operation": operation,
              "valid": not any(i.get("severity") == "error" for i in issues), "issues": issues,
              "dry_run": dry_run, "sync": sync}
    if dry_run:
        answer["card"], answer["fdo"] = card, fdo
    return answer


def create(user, display_name: str, description: str, license_id: str, card: dict, *, dry_run: bool = False) -> dict:
    """Create a card as a draft; its QID comes from ``scenario-card-<scenario.id>``."""
    qid, document, fdo = new_card(display_name, description, license_id, card)
    with _lock:
        head = store.head()
        if any(f is not None for f in store.read_raw(qid, head)):
            raise Conflict(f"The scenario card {qid} (scenario-card-{_scenario_id(document)}) exists already; "
                           "change it instead.")
        check_free(qid, "scenario-card")
        valid, issues = _validate(document, fdo)
        if not valid:
            raise Invalid(issues)
        if dry_run:
            return _answer(qid, document, fdo, "create", head, None, issues, True, "not started (dry run)")
        version = _commit(qid, document, fdo, Change("create"), user, None)
    return _answer(qid, document, fdo, "create", version, None, issues, False, _start_sync())


def change(qid: str, user, operation, *, base: str | None = None, dry_run: bool = False) -> dict:
    """Apply ``operation(card, fdo)`` to the card at the head of the branch, with the rules above.

    ``operation`` changes the documents in place and returns a :class:`Change`, or returns a new card
    and the change. Raises NotFound, EditError, Invalid, Conflict.
    """
    qid = qid.upper()
    with _lock:
        head = store.head()
        card, fdo, card_raw = _load(qid, head)
        if base and base != head:
            then_fdo, then_card = store.read_raw(qid, base)
            if then_card is None or then_fdo is None:
                raise Conflict(f"The card is not there at version {base}.")
            if _parse(then_card, "card") != card or card_releases.without_releases(
                    _parse(then_fdo, "metadata record").get("profile")) != card_releases.without_releases(fdo.get("profile")):
                raise Conflict(f"The card changed since version {base}. Download it again.")
        before = status(card)
        card, fdo = copy.deepcopy(card), copy.deepcopy(fdo)
        stored = copy.deepcopy((card, fdo))
        result = operation(card, fdo)
        if isinstance(result, tuple):
            card, result = result
        pdf = result.document is not None or result.remove_document
        if (card, fdo) == stored and not pdf:       # nothing to do: no commit
            valid, issues = _validate(card, fdo)
            return _answer(qid, card, fdo, result.operation, head, None, issues, dry_run, "not needed")
        if pdf or card_releases.content_of(card) != card_releases.content_of(stored[0]):
            card.setdefault("card", {})["status"] = "draft"
        fdo.setdefault("kernel", {})["modified"] = now()
        after = status(card)
        status_changed = f"{before} -> {after}" if before != after else None
        valid, issues = _validate(card, fdo)
        if not valid:
            raise Invalid(issues)
        if dry_run:
            return _answer(qid, card, fdo, result.operation, head, status_changed, issues, True,
                           "not started (dry run)")
        version = _commit(qid, card, fdo, result, user, card_raw)
    return _answer(qid, card, fdo, result.operation, version, status_changed, issues, False, _start_sync())


def document(qid: str, version: str | None = None) -> dict:
    """The card and its FDO as stored at ``version`` (default: the head, which may be ahead of the catalog)."""
    qid = qid.upper()
    version = version or store.head()
    card, fdo, _ = _load(qid, version)
    return {"qid": qid, "version": version, "status": status(card),
            "card_version": _dict(card.get("card")).get("card_version", ""), "card": card, "fdo": fdo}


def history(qid: str) -> list[dict]:
    """Who changed the card, when and in which version, newest first."""
    return store.history(qid.upper())


def publish(qid: str, user, bump: str = "minor", *, dry_run: bool = False) -> dict:
    """Publish the card at the head as its next version (:func:`app.card_releases.publish`)."""
    qid = qid.upper()

    def check(card: dict, fdo: dict) -> list[dict]:
        check_pin(card)
        valid, issues = _validate(card, fdo)
        if not valid:
            raise Invalid(issues)
        return issues

    def commit(card: dict, fdo: dict, raw: bytes, operation: str, version: str) -> tuple[str, bytes]:
        new = _commit(qid, card, fdo, Change(operation, note=version), user, raw)
        return new, store.read_raw(qid, new)[1]

    with _lock:
        head = store.head()
        card, fdo, raw = _load(qid, head)
        before = status(card)
        done = card_releases.publish(card, fdo, raw, head, bump, check=check, commit=commit, dry_run=dry_run)
    release, card, fdo = done["release"], done["card"], done["fdo"]
    after = status(card)
    sync = "not started (dry run)" if dry_run else (_start_sync() if done["published"] else "not needed")
    answer = _answer(qid, card, fdo, "publish", release["commit"],
                     f"{before} -> {after}" if before != after else None, done["issues"], dry_run, sync)
    return {**answer, "release": release}


def withdraw(qid: str, user, version: str, reason: str, *, dry_run: bool = False) -> dict:
    """Mark one published version as not to be used. The card itself is not touched."""
    qid = qid.upper()
    with _lock:
        head = store.head()
        card, fdo, raw = _load(qid, head)
        fdo = card_releases.withdraw(fdo, version, reason)
        commit = head
        if not dry_run:
            commit = _commit(qid, card, fdo, Change("withdraw", note=f"{version}: {reason.strip()}"), user, raw)
    return _answer(qid, card, fdo, "withdraw", commit, None, [], dry_run,
                   "not started (dry run)" if dry_run else _start_sync())
