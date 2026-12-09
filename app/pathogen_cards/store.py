"""Pathogen cards in the lakeFS repository ``pathogen-cards``: read, commit and history.

A card is two files on the branch ``main`` (there are no other branches)::

    pp/qq/rr/<QID>/<QID>.fdo.json
    pp/qq/rr/<QID>/components/pathogen-card.json

The commits made here carry metadata (``episerve_user``, ``episerve_user_id``, ``operation``,
``records``); the history of a card is read back from them.
"""

from __future__ import annotations

import json

import lakefs
from lakefs.exceptions import NotFoundException

from app.clients import lakefs as lakefs_client
from app.config import settings
from app.pathogen_cards.edit import CARD_FILE, EditError

_MAX_BYTES = 20 * 1024 * 1024
# A card is refused above this size when it is stored: it stays below the request body limit (a card is sent
# whole with PUT) and far below the limit it is read with.
MAX_WRITE_BYTES = 3 * 1024 * 1024      # below the 4 MiB request limit, so a card the API accepts can be stored


def checked_card_bytes(card: dict, indent: int) -> bytes:
    """The serialized card; EditError when it is too large to be stored (it could not be read back)."""
    data = dump_card(card, indent)
    if len(data) > MAX_WRITE_BYTES:
        raise EditError(f"The card would be {len(data) // (1024 * 1024)} MiB; the limit is "
                        f"{MAX_WRITE_BYTES // (1024 * 1024)} MiB.")
    return data


def paths(qid: str) -> tuple[str, str]:
    """The lakeFS paths of the card's FDO and of the card itself."""
    folder = lakefs_client._shard_qid(qid)
    return f"{folder}/{qid.upper()}.fdo.json", f"{folder}/components/{CARD_FILE}"


def _repo():
    return lakefs.Repository(settings.lakefs_pathogen_cards_repo, client=lakefs_client._client())


def head() -> str:
    """The commit id at the head of the branch."""
    return _repo().branch(settings.lakefs_branch).head.id


def _read(ref, path: str) -> bytes | None:
    try:
        data = ref.object(path).reader().read(_MAX_BYTES + 1)
    except NotFoundException:
        return None
    if len(data) > _MAX_BYTES:
        raise ValueError(f"{path} is larger than {_MAX_BYTES} bytes.")
    return data


def read_raw(qid: str, commit: str) -> tuple[bytes | None, bytes | None]:
    """The FDO and the card as stored at a commit; ``None`` for a file that is not there."""
    ref = _repo().ref(commit)
    fdo_path, card_path = paths(qid)
    return _read(ref, fdo_path), _read(ref, card_path)


class Pending(Exception):
    """The branch holds changes nobody committed; a commit now would take them along."""


def write(qid: str, card: dict, fdo: dict, message: str, metadata: dict[str, str], indent: int = 1) -> str:
    """Store both files and commit them in one commit; returns the new commit id.

    A lakeFS commit takes every uncommitted change of the branch. So the branch must be clean
    before the upload (else :class:`Pending`), the caller must hold one lock for all cards, and a
    failed upload or commit is undone, so that no later commit picks it up.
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
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        for path in (card_path, fdo_path):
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
        out.append({
            "version": commit.id,
            "at": commit.creation_date,
            "message": commit.message,
            "user": meta.get("episerve_user") or commit.committer,
            "operation": meta.get("operation", ""),
            "records": [r for r in meta.get("records", "").split(",") if r],
        })
    return out


def dump_card(card: dict, indent: int = 1) -> bytes:
    """The card as the hand-written cards are stored: UTF-8, final newline, the card's own indentation."""
    return (json.dumps(card, indent=indent, ensure_ascii=False) + "\n").encode("utf-8")


def indent_of(data: bytes | None) -> int:
    """The indentation of a stored JSON file (spaces before the first key), so that a change keeps it."""
    if data:
        lines = data.decode("utf-8", errors="replace").splitlines()
        if len(lines) > 1 and lines[1].startswith(" "):
            return len(lines[1]) - len(lines[1].lstrip(" "))
    return 1


def dump_fdo(fdo: dict) -> bytes:
    return (json.dumps(fdo, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
