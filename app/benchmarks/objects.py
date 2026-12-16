"""The objects of benchmarks in the lakeFS repository ``benchmarks``: the files of a draft and the commits.

A benchmark is one object with one QID for its whole life, in the layout every other object uses::

    pp/qq/rr/<QID>/<QID>.fdo.json
    pp/qq/rr/<QID>/components/benchmark-definition.json      (a draft: the definition so far)
    pp/qq/rr/<QID>/components/input.parquet, reference.parquet (once final)
    pp/qq/rr/<QID>/leaderboard.json                            (the runs on its leaderboard)

A draft's FDO is mutable and names the draft's name, description and owner in ``profile.episerveBenchmark``
(``status: draft``); the sync registers it in the catalog marked as a draft. The owner is the user's pseudonym
(``episerve_user_<id>``): no user name or e-mail goes into a file, a commit message or commit metadata.

Commits follow the rules of the card stores (:mod:`app.scenario_cards.store`): the branch must be clean before
the upload (else :class:`Pending`), a failed upload or commit is undone, and the callers hold :data:`lock` around
a commit and the database write that goes with it (the API server runs one replica).
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone

import lakefs
from episerve_specs import validate as validate_spec
from lakefs.exceptions import NotFoundException

from app import users
from app.benchmarks import descriptor, fdo
from app.benchmarks.definition import _materialized_column, covariates_from_row
from app.benchmarks.errors import InvalidDraft, MalformedObject, MissingObject
from app.clients import lakefs as lakefs_client
from app.config import settings
from app.pathogen_cards.store import Pending  # noqa: F401 (re-exported)

DEFINITION = descriptor.COMPONENT

lock = threading.RLock()


def pseudonym(user_id: int | None) -> str | None:
    """The public name of the user with this id (``episerve_user_<id>``), or None without a user."""
    return users.pseudonym(user_id) if user_id is not None else None


def owner_of(row: dict) -> str | None:
    """The owner of a draft: the pseudonym of its creator, or (a draft without a recorded creator, published by
    an admin) the owner recorded with its QID in the ``materialized`` column; None if neither."""
    owner = pseudonym(row.get("created_by"))
    if owner is None:
        stored = _materialized_column(row)
        if isinstance(stored, dict) and isinstance(stored.get("owner"), str):
            owner = stored["owner"]
    return owner


def paths(qid: str) -> tuple[str, str]:
    """The lakeFS paths of a draft's FDO and of its definition."""
    return fdo.fdo_path(qid), fdo.component_path(qid, DEFINITION)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _draft_fdo(qid: str, row: dict, owner: str) -> dict:
    name, description = row["name"], row.get("description")
    source_qids = sorted({row["dataset_qid"], *(c.dataset_qid for c in covariates_from_row(row))})
    now = _now()
    return {
        "@context": [
            "https://w3id.org/fdo/context/v1",
            {"schema": "https://schema.org/", "prov": "http://www.w3.org/ns/prov#",
             "fdo": "https://w3id.org/fdo/vocabulary/"},
        ],
        "@id": qid,
        "@type": "DigitalObject",
        "conformsTo": fdo.FDO_CONFORMS_TO,
        "kernel": {
            "@id": qid,
            "digitalObjectType": "https://schema.org/Dataset",
            "primaryIdentifier": qid,
            "kernelVersion": "v1",
            "immutable": False,
            "modified": now,
            "fdo:hasComponent": [{"@id": f"#{DEFINITION}", "componentId": DEFINITION, "mediaType": "application/json",
                                  "conformsTo": descriptor.CONFORMS_TO}],
        },
        "profile": {
            "@context": "https://schema.org/",
            "@type": "Dataset",
            "@id": qid,
            "name": f"benchmark-{qid.lower()}",
            "display_name": f"Benchmark: {name}",
            "description": description or "",
            "url": "",
            "additionalType": "benchmarks",
            "accessRights": "open",
            "episerveBenchmark": {"status": "draft", "name": name, "description": description, "owner": owner},
        },
        "provenance": {
            "prov:generatedAtTime": now,
            "prov:wasAttributedTo": "EPISERVE benchmark designer",
            "prov:wasDerivedFrom": fdo.derived_from(source_qids, None, None),
        },
    }


def _fdo_bytes(record: dict) -> bytes:
    return json.dumps(record, indent=2, ensure_ascii=False).encode("utf-8")


def _spec_errors(record: dict) -> list[str]:
    result = validate_spec(record, spec="fdo")
    return [f"{i.get('path', '')}: {i.get('message', '')}" for i in result.to_dict()["issues"]
            if i.get("severity") == "error"]


def draft_files(qid: str, row: dict, *, owner: str | None = None) -> dict[str, bytes]:
    """The FDO and the draft definition of a draft benchmark, keyed by their lakeFS paths.

    Args:
        qid: The draft's QID.
        row: The draft (name, description, definition, ``created_by``, ``created_at``).
        owner: The owner's pseudonym; default :func:`owner_of` the row.

    Raises:
        InvalidDraft: The draft has no owner (``created_by``), or a file would not meet its spec.
    """
    owner = owner or owner_of(row)
    if owner is None:
        raise InvalidDraft("A draft in lakeFS needs an owner (the user who created it).")
    qid = qid.upper()
    definition = descriptor.build_draft(row)
    errors = descriptor.spec_errors(json.loads(definition))
    record = _draft_fdo(qid, row, owner)
    errors += _spec_errors(record)
    if errors:
        raise InvalidDraft("The draft does not meet its spec: " + "; ".join(errors))
    fdo_path, definition_path = paths(qid)
    return {fdo_path: _fdo_bytes(record), definition_path: definition}


def _branch():
    repo = lakefs.Repository(settings.lakefs_benchmarks_repo, client=lakefs_client._client())
    return repo.branch(settings.lakefs_branch)


def commit(qid: str, files: dict[str, bytes], message: str, *, delete=(), metadata: dict[str, str] | None = None) -> str:
    """Upload ``files``, delete the paths in ``delete`` and commit it all in one commit; returns the commit id.

    Only files of the object ``qid`` are accepted: its FDO, its components and its ``leaderboard.json``. A
    path in ``delete`` that is not there is skipped; when nothing changed no commit is made and the head is
    returned (a retried delete).

    Raises:
        ValueError: A path that is not a file of this object.
        Pending: The branch holds uncommitted changes, which would otherwise be committed with these.
    """
    delete = list(delete)
    bad = [path for path in (*files, *delete) if not lakefs_client.benchmark_path_ok(path, qid)]
    if bad:
        raise ValueError("Not a file of benchmark object " + qid + ": " + ", ".join(bad))
    with lock:
        branch = _branch()
        pending = [c.path for c in branch.uncommitted(max_amount=5)]
        if pending:
            raise Pending("The branch has uncommitted changes (" + ", ".join(pending) + "); commit or reset them "
                          "first, or they would be committed with this change.")
        try:
            for path, data in files.items():
                branch.object(path).upload(data=data, mode="wb", pre_sign=False)
            for path in delete:
                try:
                    branch.object(path).delete()
                except NotFoundException:
                    pass
            if not files and not any(True for _ in branch.uncommitted(max_amount=1)):
                return branch.head.id
            return branch.commit(message=message, metadata=metadata or {}).id
        except Exception:
            for path in (*files, *delete):
                try:
                    branch.reset_changes(path_type="object", path=path)
                except Exception:   # noqa: BLE001 -- keep the first error
                    pass
            raise


def read_head(qid: str) -> tuple[str, dict | None, bytes | None]:
    """The head commit of the branch and, at it, the object's FDO (None when it is not there) and its
    ``benchmark-definition.json`` (None when it is not there)."""
    fdo_path, definition_path = paths(qid.upper())
    with lock:
        branch = _branch()
        head = branch.head.id

        def read(path):
            try:
                return branch.object(path).reader().read()
            except NotFoundException:
                return None

        record = read(fdo_path)
        return head, json.loads(record) if record is not None else None, read(definition_path)


def update_profile(qid: str, *, message: str | None = None, metadata: dict[str, str] | None = None, **fields) -> str:
    """Change keys of ``profile.episerveBenchmark`` in the object's FDO (nothing else) and commit it.

    When the keys have these values already, no commit is made (a retried change) and the head is returned.

    Returns:
        The commit id.

    Raises:
        MissingObject: The object has no FDO at the head of the branch.
        MalformedObject: The changed FDO would not meet its spec.
    """
    qid = qid.upper()
    with lock:
        head, record, _ = read_head(qid)
        if record is None:
            raise MissingObject(f"Benchmark object {qid} is not in lakeFS.")
        profile = record.setdefault("profile", {}).setdefault("episerveBenchmark", {})
        if all(key in profile and profile[key] == value for key, value in fields.items()):
            return head
        profile.update(fields)
        errors = _spec_errors(record)
        if errors:
            raise MalformedObject("The changed record does not meet its spec: " + "; ".join(errors))
        return commit(qid, {fdo.fdo_path(qid): _fdo_bytes(record)},
                      message or f"{qid}: set " + ", ".join(sorted(fields)), metadata=metadata)
