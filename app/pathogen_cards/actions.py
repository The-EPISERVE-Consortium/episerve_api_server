"""Create and change pathogen cards: read the head, apply a change, validate, commit, start the sync.

Every write goes through :func:`change` (or :func:`create`): a request either commits a valid card
or changes nothing. The rules of a change are in :mod:`app.pathogen_cards.edit`.

Concurrent writes: one lock per card in this process (the API server runs one replica), one lock
for the commit itself (a lakeFS commit takes every uncommitted file of the branch), and a check just
before the commit that nobody else (e.g. ``lakectl``) changed the card meanwhile.
A request may also name the ``base`` version it was prepared from: then a change of the card (or of
the records the request names) since that version is refused with :class:`Conflict`.
"""

from __future__ import annotations

import copy
import json
import logging
import re
import threading
from collections import defaultdict
from typing import Callable

from episerve_specs import validate

from app import card_releases
from app.clients import prefect as prefect_client
from app.config import settings
from app.pathogen_cards import edit, store
from app.qid import check_free
from app.pathogen_cards.edit import Change, Conflict, EditError, NotFound

log = logging.getLogger(__name__)

_guard = threading.Lock()
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)
_repo_lock = threading.Lock()


class Invalid(EditError):
    """The changed card would not be valid; nothing was written (HTTP 422)."""

    def __init__(self, issues: list[dict]):
        errors = [i for i in issues if i.get("severity") == "error"]
        super().__init__(f"The change would make the card invalid ({len(errors)} error(s)); nothing was written.")
        self.issues = issues


def _lock(qid: str) -> threading.Lock:
    with _guard:
        return _locks[qid.upper()]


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
        raise NotFound(f"There is no pathogen card '{qid}'.")
    return _parse(card_raw, "card"), _parse(fdo_raw, "metadata record"), card_raw


def _check_base(qid: str, base: str, current: dict, current_fdo: dict, scope) -> None:
    """Refuse when the card and its metadata record (``scope='card'``) or the named records changed since ``base``."""
    fdo_raw, card_raw = store.read_raw(qid, base)
    if card_raw is None or fdo_raw is None:
        raise Conflict(f"The card is not there at version {base}.")
    then = _parse(card_raw, "card")
    if scope == "card":
        if card_releases.without_releases(_parse(fdo_raw, "metadata record").get("profile")) != \
                card_releases.without_releases(current_fdo.get("profile")):
            raise Conflict(f"The title, description or licence changed since version {base}. Download it again.")
        if then != current:
            ids = _changed_ids(then, current)
            raise Conflict(f"The card changed since version {base}"
                           f"{': ' + ', '.join(ids[:20]) if ids else ''}. Download it again.")
        return
    for record_id in scope or []:
        old = next((r for r in edit.records(then) if r.get("id") == record_id), None)
        new = next((r for r in edit.records(current) if r.get("id") == record_id), None)
        if old != new:
            raise Conflict(f"The record {record_id} changed since version {base}. Read it again.")


def _changed_ids(then: dict, now: dict) -> list[str]:
    """Ids of the records added, removed or changed between two versions of a card."""
    old = {str(r.get("id")): r for r in edit.records(then)}
    new = {str(r.get("id")): r for r in edit.records(now)}
    return sorted(i for i in old.keys() | new.keys() if old.get(i) != new.get(i))


def _validate(card: dict, fdo: dict) -> tuple[bool, list[dict]]:
    card_result = validate(card, spec="pathogen-card").to_dict()
    fdo_result = validate(fdo, spec="fdo").to_dict()
    issues = card_result["issues"] + [{**i, "path": f"fdo:{i.get('path', '')}"} for i in fdo_result["issues"]]
    return card_result["valid"] and fdo_result["valid"], issues


def _start_citations() -> None:
    """Rebuild the citation index a few minutes later (the hourly run does it anyway); never fails the change."""
    if not settings.prefect_citations_sync_deployment:
        return
    try:
        prefect_client.trigger_citations_sync()
    except Exception as e:
        log.warning("Could not schedule the citations sync: %s", e)


def _start_sync() -> str:
    if not settings.prefect_api_url or not settings.prefect_pathogen_card_sync_deployment:
        return "not configured"
    try:
        prefect_client.trigger_pathogen_card_sync()
        _start_citations()
        return "started"
    except Exception as e:      # the commit stands; the hourly sync picks it up
        log.warning("Could not start the pathogen card sync: %s", e)
        return "not started (the hourly sync will pick the change up)"


def _commit(qid: str, card: dict, fdo: dict, change: Change, user, card_raw_read: bytes) -> str:
    # One commit at a time for all cards: a lakeFS commit takes every uncommitted file of the branch.
    with _repo_lock:
        return _commit_locked(qid, card, fdo, change, user, card_raw_read)


def _commit_locked(qid: str, card: dict, fdo: dict, change: Change, user, card_raw_read: bytes) -> str:
    # Nobody else (lakectl, the web interface) may have changed the card since it was read.
    _, card_raw_now = store.read_raw(qid, store.head())
    if card_raw_now != card_raw_read:
        raise Conflict("The card was changed by someone else meanwhile. Try again.")
    listed = ", ".join(change.records[:20]) + (" …" if len(change.records) > 20 else "")
    message = f"{qid}: {change.operation} {listed}".rstrip() + (f": {change.note}" if change.note else "") \
        + f" ({user.name})"
    metadata = {"episerve_user": user.name, "episerve_user_id": str(user.id),
                "operation": change.operation, "records": ",".join(change.records)}
    return store.write(qid, card, fdo, message, metadata, indent=store.indent_of(card_raw_read))


_RECORD_PATH = re.compile(r"^records/(\d+)(/|$)")


def relevant_issues(card: dict, change: Change, issues: list[dict]) -> tuple[list[dict], int]:
    """The issues that concern the change, and the number of other warnings.

    Kept: every error, and the warnings of the records the change touched and of the card itself
    (paths outside ``records``). The warnings of the other records describe the card as it was;
    ``GET /pathogen-cards/{qid}`` lists them all.
    """
    touched = {i for i, r in enumerate(edit.records(card)) if r.get("id") in set(change.records)}
    shown, others = [], 0
    for issue in issues:
        match = _RECORD_PATH.match(str(issue.get("path", "")))
        if issue.get("severity") == "error" or not match or int(match.group(1)) in touched:
            shown.append(issue)
        else:
            others += 1
    return shown, others


def _answer(qid, card, fdo, change, version, status_changed, valid, issues, dry_run, sync) -> dict:
    shown, others = relevant_issues(card, change, issues)
    answer = {
        "qid": qid, "version": version,
        "card_version": edit._dict(card.get("card")).get("card_version", ""),
        "status": edit.status(card), "status_changed": status_changed, "releases": card_releases.of(fdo),
        "operation": change.operation, "changed": change.records,
        "valid": valid, "issues": shown, "other_warnings": others, "dry_run": dry_run, "sync": sync,
    }
    if dry_run:
        answer["card"], answer["fdo"] = card, fdo
    return answer


def change(qid: str, user, operation: Callable[[dict, dict], tuple[dict, Change] | Change], *,
           base: str | None = None, scope="card", dry_run: bool = False) -> dict:
    """Apply ``operation(card, fdo)`` to the card at the head of the branch, with all the rules.

    ``operation`` changes the documents in place and returns a :class:`Change`, or returns a new
    card and the change (for a whole-document replacement).

    Raises:
        NotFound, EditError, Invalid, Conflict.
    """
    qid = qid.upper()
    with _lock(qid):
        head = store.head()
        card, fdo, card_raw = _load(qid, head)
        if base and base != head:
            _check_base(qid, base, card, fdo, scope)
        card, fdo = copy.deepcopy(card), copy.deepcopy(fdo)
        before = copy.deepcopy(card_releases.content_of(card))
        result = operation(card, fdo)
        if isinstance(result, tuple):
            card, result = result
        status_changed = edit.finish(card, fdo, result, content_changed=card_releases.content_of(card) != before)
        edit.name_card_spec(fdo)                 # a record written before the card spec was named on it
        valid, issues = _validate(card, fdo)
        if not result.records:      # nothing to do: no commit, no new version
            return _answer(qid, card, fdo, result, head, None, valid, issues, dry_run, "not needed")
        if not valid:
            raise Invalid(relevant_issues(card, result, issues)[0])
        if dry_run:
            return _answer(qid, card, fdo, result, head, status_changed, valid, issues, True, "not started (dry run)")
        version = _commit(qid, card, fdo, result, user, card_raw)
    return _answer(qid, card, fdo, result, version, status_changed, valid, issues, False, _start_sync())


def create(user, name: str, display_name: str, description: str, license_id: str, card: dict,
           *, dry_run: bool = False) -> dict:
    """Create a card from its name (which gives the QID) and its content, as a draft."""
    qid, document, fdo, result = edit.new_card(name, display_name, description, license_id, card)
    with _lock(qid):
        head = store.head()
        fdo_raw, card_raw = store.read_raw(qid, head)
        if fdo_raw is not None or card_raw is not None:
            raise Conflict(f"The card {qid} ({name}) exists already; change it instead.")
        check_free(qid, "pathogen-card")
        valid, issues = _validate(document, fdo)
        if not valid:
            raise Invalid(issues)
        if dry_run:
            return _answer(qid, document, fdo, result, head, None, valid, issues, True, "not started (dry run)")
        version = _commit(qid, document, fdo, result, user, None)
    return _answer(qid, document, fdo, result, version, None, valid, issues, False, _start_sync())


def document(qid: str, version: str | None = None) -> dict:
    """The card and its FDO as stored at ``version`` (default: the head, which may be ahead of the catalog)."""
    qid = qid.upper()
    version = version or store.head()
    card, fdo, _ = _load(qid, version)
    return {"qid": qid, "version": version, "status": edit.status(card),
            "card_version": edit._dict(card.get("card")).get("card_version", ""), "card": card, "fdo": fdo}


def history(qid: str, record_id: str | None = None) -> list[dict]:
    """Who changed the card (or one record of it), when and in which version, newest first."""
    entries = store.history(qid.upper())
    if record_id:
        # commits made by hand (lakectl) carry no metadata: they may have changed any record
        entries = [e for e in entries if record_id in e["records"] or not e["operation"]]
    return entries


def publish(qid: str, user, bump: str = "minor", *, dry_run: bool = False) -> dict:
    """Publish the card at the head as its next version (:func:`app.card_releases.publish`)."""
    qid = qid.upper()

    def check(card: dict, fdo: dict) -> list[dict]:
        edit.check_publishable(card)
        valid, issues = _validate(card, fdo)
        if not valid:
            raise Invalid(issues)
        return []

    def commit(card: dict, fdo: dict, raw: bytes, operation: str, version: str) -> tuple[str, bytes]:
        edit.name_card_spec(fdo)
        new = _commit(qid, card, fdo, Change(operation, ["card"], note=version), user, raw)
        return new, store.read_raw(qid, new)[1]

    with _lock(qid):
        head = store.head()
        card, fdo, raw = _load(qid, head)
        before = edit.status(card)
        done = card_releases.publish(card, fdo, raw, head, bump, check=check, commit=commit, dry_run=dry_run)
    release, card, fdo = done["release"], done["card"], done["fdo"]
    after = edit.status(card)
    change_ = Change("publish", [])
    sync = "not started (dry run)" if dry_run else (_start_sync() if done["published"] else "not needed")
    answer = _answer(qid, card, fdo, change_, release["commit"],
                     f"{before} -> {after}" if before != after else None, True, [], dry_run, sync)
    return {**answer, "release": release}


def withdraw(qid: str, user, version: str, reason: str, *, dry_run: bool = False) -> dict:
    """Mark one published version as not to be used. The card itself is not touched."""
    qid = qid.upper()
    with _lock(qid):
        head = store.head()
        card, fdo, raw = _load(qid, head)
        fdo = card_releases.withdraw(fdo, version, reason)
        commit = head
        if not dry_run:
            commit = _commit(qid, card, fdo, Change("withdraw", ["card"], note=f"{version}: {reason.strip()}"), user, raw)
    return _answer(qid, card, fdo, Change("withdraw", []), commit, None, True, [], dry_run,
                   "not started (dry run)" if dry_run else _start_sync())
