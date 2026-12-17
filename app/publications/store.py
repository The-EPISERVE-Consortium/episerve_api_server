"""Publications in the lakeFS repository ``publications``: read, commit and history.

A publication is one file on the branch ``main`` (there are no other branches)::

    pp/qq/rr/<QID>/<QID>.fdo.json

Its content is in the schema.org profile of the FDO (spec 0.25.0). The same layout and commit rules as the
pathogen cards (:mod:`app.pathogen_cards.store`), whose helpers are reused; commits made here carry
``episerve_user``, ``episerve_user_id`` and ``operation``.
"""

from __future__ import annotations

import lakefs

from app.clients import lakefs as lakefs_client
from app.config import settings
from app.pathogen_cards.store import (  # noqa: F401 (re-exported)
    Pending, _read, dump_card, dump_fdo, indent_of,
)


def path(qid: str) -> str:
    """The lakeFS path of the publication's FDO."""
    return f"{lakefs_client._shard_qid(qid)}/{qid.upper()}.fdo.json"


def _repo():
    return lakefs.Repository(settings.lakefs_publications_repo, client=lakefs_client._client())


def head() -> str:
    """The commit id at the head of the branch."""
    return _repo().branch(settings.lakefs_branch).head.id


def read_raw(qid: str, commit: str) -> bytes | None:
    """The FDO as stored at a commit; ``None`` when it is not there."""
    return _read(_repo().ref(commit), path(qid))


def _clean_branch(branch) -> None:
    pending = [c.path for c in branch.uncommitted(max_amount=5)]
    if pending:
        raise Pending("The branch has uncommitted changes (" + ", ".join(pending) + "); commit or reset them "
                      "first, or they would be committed with this change.")


def write(qid: str, fdo: dict, message: str, metadata: dict[str, str]) -> str:
    """Store the FDO and commit it; returns the new commit id.

    The branch must be clean before the upload (else :class:`Pending`); a failed upload or commit
    is undone, so that no later commit picks it up.
    """
    fdo_path = path(qid)
    branch = _repo().branch(settings.lakefs_branch)
    _clean_branch(branch)
    try:
        branch.object(fdo_path).upload(data=dump_fdo(fdo), mode="wb", pre_sign=False)
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        try:
            branch.reset_changes(path_type="object", path=fdo_path)
        except Exception:   # noqa: BLE001 -- keep the first error
            pass
        raise


def fulltext_path(qid: str, ext: str) -> str:
    """The lakeFS path of the publication's full text (``pdf`` or ``html``). It is not a component of the FDO."""
    return f"{lakefs_client._shard_qid(qid)}/fulltext/{qid.upper()}_fulltext.{ext}"


def write_fulltext(qid: str, files: dict[str, bytes], message: str, metadata: dict[str, str]) -> str:
    """Store the full-text files (keys ``pdf``, ``html``) in one commit; returns the commit id.

    The same rules as :func:`write`: the branch must be clean first, and a failure is undone.
    """
    branch = _repo().branch(settings.lakefs_branch)
    _clean_branch(branch)
    paths = {fulltext_path(qid, ext): data for ext, data in files.items()}
    try:
        for file_path, data in paths.items():
            branch.object(file_path).upload(data=data, mode="wb", pre_sign=False)
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        for file_path in paths:
            try:
                branch.reset_changes(path_type="object", path=file_path)
            except Exception:   # noqa: BLE001 -- keep the first error
                pass
        raise


def delete(qid: str, message: str, metadata: dict[str, str]) -> str:
    """Remove the FDO and the full-text files in one commit (the old versions stay in the history); returns the commit id.

    The branch must be clean first (else :class:`Pending`); a failed removal or commit is undone.
    """
    fdo_path = path(qid)
    branch = _repo().branch(settings.lakefs_branch)
    _clean_branch(branch)
    fulltext = fdo_path.rsplit("/", 1)[0] + "/fulltext/"
    paths = [fdo_path] + [entry.path for entry in branch.objects(prefix=fulltext)]
    try:
        for file_path in paths:
            branch.object(file_path).delete()
        return branch.commit(message=message, metadata=metadata).id
    except Exception:
        for file_path in paths:
            try:
                branch.reset_changes(path_type="object", path=file_path)
            except Exception:   # noqa: BLE001 -- keep the first error
                pass
        raise


def history(qid: str, limit: int = 200) -> list[dict]:
    """The commits that changed the publication, newest first."""
    ref = _repo().ref(settings.lakefs_branch)
    out = []
    for commit in ref.log(max_amount=limit, objects=[path(qid)]):
        meta = commit.metadata or {}
        out.append({"version": commit.id, "at": commit.creation_date, "message": commit.message,
                    "user": meta.get("episerve_user") or commit.committer, "operation": meta.get("operation", "")})
    return out
