"""Publications in the lakeFS repository ``publications``: read, commit and history.

A publication is two files on the branch ``main`` (there are no other branches)::

    pp/qq/rr/<QID>/<QID>.fdo.json
    pp/qq/rr/<QID>/components/publication.json

The same layout and commit rules as the pathogen cards (:mod:`app.pathogen_cards.store`), whose
helpers are reused; commits made here carry ``episerve_user``, ``episerve_user_id`` and ``operation``.
"""

from __future__ import annotations

import lakefs

from app.clients import lakefs as lakefs_client
from app.config import settings
from app.pathogen_cards.store import (  # noqa: F401 (re-exported)
    Pending, _read, checked_card_bytes, dump_card, dump_fdo, indent_of,
)

RECORD_FILE = "publication.json"


def paths(qid: str) -> tuple[str, str]:
    """The lakeFS paths of the publication's FDO and of the record itself."""
    folder = lakefs_client._shard_qid(qid)
    return f"{folder}/{qid.upper()}.fdo.json", f"{folder}/components/{RECORD_FILE}"


def _repo():
    return lakefs.Repository(settings.lakefs_publications_repo, client=lakefs_client._client())


def head() -> str:
    """The commit id at the head of the branch."""
    return _repo().branch(settings.lakefs_branch).head.id


def read_raw(qid: str, commit: str) -> tuple[bytes | None, bytes | None]:
    """The FDO and the record as stored at a commit; ``None`` for a file that is not there."""
    ref = _repo().ref(commit)
    fdo_path, record_path = paths(qid)
    return _read(ref, fdo_path), _read(ref, record_path)


def write(qid: str, record: dict, fdo: dict, message: str, metadata: dict[str, str], indent: int = 2) -> str:
    """Store both files and commit them in one commit; returns the new commit id.

    The branch must be clean before the upload (else :class:`Pending`); a failed upload or commit
    is undone, so that no later commit picks it up.
    """
    fdo_path, record_path = paths(qid)
    data = checked_card_bytes(record, indent)
    branch = _repo().branch(settings.lakefs_branch)
    pending = [c.path for c in branch.uncommitted(max_amount=5)]
    if pending:
        raise Pending("The branch has uncommitted changes (" + ", ".join(pending) + "); commit or reset them "
                      "first, or they would be committed with this change.")
    try:
        branch.object(record_path).upload(data=data, mode="wb", pre_sign=False)
        branch.object(fdo_path).upload(data=dump_fdo(fdo), mode="wb", pre_sign=False)
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        for path in (record_path, fdo_path):
            try:
                branch.reset_changes(path_type="object", path=path)
            except Exception:   # noqa: BLE001 -- keep the first error
                pass
        raise


def delete(qid: str, message: str, metadata: dict[str, str]) -> str:
    """Remove both files and commit that in one commit (the old versions stay in the history); returns the commit id.

    The branch must be clean first (else :class:`Pending`); a failed removal or commit is undone.
    """
    fdo_path, record_path = paths(qid)
    branch = _repo().branch(settings.lakefs_branch)
    pending = [c.path for c in branch.uncommitted(max_amount=5)]
    if pending:
        raise Pending("The branch has uncommitted changes (" + ", ".join(pending) + "); commit or reset them "
                      "first, or they would be committed with this change.")
    try:
        branch.object(record_path).delete()
        branch.object(fdo_path).delete()
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        for path in (record_path, fdo_path):
            try:
                branch.reset_changes(path_type="object", path=path)
            except Exception:   # noqa: BLE001 -- keep the first error
                pass
        raise


def history(qid: str, limit: int = 200) -> list[dict]:
    """The commits that changed the publication or its FDO, newest first."""
    ref = _repo().ref(settings.lakefs_branch)
    out = []
    for commit in ref.log(max_amount=limit, objects=list(paths(qid))):
        meta = commit.metadata or {}
        out.append({"version": commit.id, "at": commit.creation_date, "message": commit.message,
                    "user": meta.get("episerve_user") or commit.committer, "operation": meta.get("operation", "")})
    return out
