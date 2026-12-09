"""Scenario cards in the lakeFS repository ``scenario-cards``: read, commit and history.

A card is two files (and optionally a PDF) on the branch ``main`` (there are no other branches)::

    pp/qq/rr/<QID>/<QID>.fdo.json
    pp/qq/rr/<QID>/components/scenario-card.json
    pp/qq/rr/<QID>/components/scenario-description.pdf      (optional, see scenario.document)

The same layout and commit rules as the pathogen cards (:mod:`app.pathogen_cards.store`), whose
helpers are reused; commits made here carry ``episerve_user``, ``episerve_user_id`` and ``operation``.
"""

from __future__ import annotations

import lakefs
from episerve_specs.specs.scenario_card import DOCUMENT_COMPONENT
from lakefs.exceptions import NotFoundException

from app.clients import lakefs as lakefs_client
from app.config import settings
from app.pathogen_cards.store import (  # noqa: F401 (re-exported)
    Pending, _read, checked_card_bytes, dump_card, dump_fdo, indent_of,
)

CARD_FILE = "scenario-card.json"
DOCUMENT_FILE = DOCUMENT_COMPONENT


def paths(qid: str) -> tuple[str, str]:
    """The lakeFS paths of the card's FDO and of the card itself."""
    folder = lakefs_client._shard_qid(qid)
    return f"{folder}/{qid.upper()}.fdo.json", f"{folder}/components/{CARD_FILE}"


def _repo():
    return lakefs.Repository(settings.lakefs_scenario_cards_repo, client=lakefs_client._client())


def head() -> str:
    """The commit id at the head of the branch."""
    return _repo().branch(settings.lakefs_branch).head.id


def read_raw(qid: str, commit: str) -> tuple[bytes | None, bytes | None]:
    """The FDO and the card as stored at a commit; ``None`` for a file that is not there."""
    ref = _repo().ref(commit)
    fdo_path, card_path = paths(qid)
    return _read(ref, fdo_path), _read(ref, card_path)


def document_path(qid: str) -> str:
    """The lakeFS path of the card's PDF."""
    return f"{lakefs_client._shard_qid(qid)}/components/{DOCUMENT_FILE}"


def write(qid: str, card: dict, fdo: dict, message: str, metadata: dict[str, str], indent: int = 2, *,
          document: bytes | None = None, remove_document: bool = False) -> str:
    """Store both files and commit them in one commit; returns the new commit id.

    ``document`` is a PDF stored with them (replacing the one there); ``remove_document`` deletes it.

    The branch must be clean before the upload (else :class:`Pending`); a failed upload or commit
    is undone, so that no later commit picks it up.
    """
    fdo_path, card_path = paths(qid)
    card_data = checked_card_bytes(card, indent)
    branch = _repo().branch(settings.lakefs_branch)
    pending = [c.path for c in branch.uncommitted(max_amount=5)]
    if pending:
        raise Pending("The branch has uncommitted changes (" + ", ".join(pending) + "); commit or reset them "
                      "first, or they would be committed with this change.")
    try:
        branch.object(card_path).upload(data=card_data, mode="wb", pre_sign=False)
        branch.object(fdo_path).upload(data=dump_fdo(fdo), mode="wb", pre_sign=False)
        if document is not None:
            branch.object(document_path(qid)).upload(data=document, mode="wb", pre_sign=False)
        elif remove_document:
            try:
                branch.object(document_path(qid)).delete()
            except NotFoundException:
                pass
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        for path in (card_path, fdo_path, document_path(qid)):
            try:
                branch.reset_changes(path_type="object", path=path)
            except Exception:   # noqa: BLE001 -- keep the first error
                pass
        raise


def history(qid: str, limit: int = 200) -> list[dict]:
    """The commits that changed the card or its FDO, newest first."""
    ref = _repo().ref(settings.lakefs_branch)
    out = []
    for commit in ref.log(max_amount=limit, objects=list(paths(qid))):
        meta = commit.metadata or {}
        out.append({"version": commit.id, "at": commit.creation_date, "message": commit.message,
                    "user": meta.get("episerve_user") or commit.committer, "operation": meta.get("operation", "")})
    return out
