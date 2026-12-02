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
from app.pathogen_cards.edit import CARD_FILE

_MAX_BYTES = 20 * 1024 * 1024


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


def write(qid: str, card: dict, fdo: dict, message: str, metadata: dict[str, str], indent: int = 1) -> str:
    """Store both files and commit them in one commit; returns the new commit id."""
    fdo_path, card_path = paths(qid)
    branch = _repo().branch(settings.lakefs_branch)
    branch.object(card_path).upload(data=dump_card(card, indent), mode="wb", pre_sign=False)
    branch.object(fdo_path).upload(data=dump_fdo(fdo), mode="wb", pre_sign=False)
    branch.commit(message=message, metadata=metadata)
    return branch.head.id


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
