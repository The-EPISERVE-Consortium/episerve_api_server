"""Which model runs are on a benchmark's leaderboard, recorded in ``leaderboard.json`` of the benchmark's object.

The file lies next to the object's FDO, outside ``components/``::

    {"schema_version": 1, "benchmark": "<QID>",
     "runs": [{"run_qid": "Q…", "added_at": "<ISO 8601>", "added_by": "episerve_user_<id>" or null}]}

The runs are sorted by ``run_qid``. It records membership only; the scores are in the database. Both functions read
the file at the head commit, change it and commit it while holding :data:`app.benchmarks.objects.lock`, and are
idempotent, so an add or removal whose database write failed can be repeated.
"""

import json
from datetime import datetime, timezone

from app.benchmarks import objects
from app.benchmarks.errors import MalformedObject
from app.benchmarks.fdo import shard
from app.clients import lakefs as lakefs_client

SCHEMA_VERSION = 1


def path(qid: str) -> str:
    """The lakeFS path of the leaderboard file of the benchmark object ``qid``."""
    return f"{shard(qid)}/leaderboard.json"


def _read(qid: str) -> tuple[str, list[dict]]:
    """The head commit of the branch and the runs recorded at it (none when there is no file).

    Raises:
        MalformedObject: The file is not a leaderboard file of this object; it is left as it is.
    """
    head = objects._branch().head.id
    data = lakefs_client.read_benchmark_leaderboard(head, qid)
    if data is None:
        return head, []
    try:
        content = json.loads(data)
        runs = content["runs"]
        ok = (content["schema_version"] == SCHEMA_VERSION and content["benchmark"] == qid and isinstance(runs, list)
              and all(isinstance(run, dict) and isinstance(run.get("run_qid"), str) for run in runs))
    except (ValueError, TypeError, KeyError):
        ok = False
    if not ok:
        raise MalformedObject(f"{path(qid)} is not a leaderboard file (schema_version {SCHEMA_VERSION}) of {qid}.")
    return head, runs


def _write(qid: str, runs: list[dict], message: str, operation: str, by: int | None) -> str:
    content = {"schema_version": SCHEMA_VERSION, "benchmark": qid,
               "runs": sorted(runs, key=lambda run: run["run_qid"])}
    metadata = {"operation": operation}
    if by is not None:
        metadata.update(episerve_user=objects.pseudonym(by), episerve_user_id=str(by))
    data = (json.dumps(content, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    return objects.commit(qid, {path(qid): data}, message, metadata=metadata)


def add(qid: str, run_qid: str, by: int | None) -> str:
    """Record that the run ``run_qid`` is on the leaderboard of the benchmark object ``qid``.

    Args:
        qid: QID of the final benchmark's object.
        run_qid: QID of the model run.
        by: Id of the user who adds it (stored as the pseudonym), or None.

    Returns:
        The head commit; when the run is recorded already, nothing is written and its entry stays as it is.

    Raises:
        MalformedObject: The existing file is not a leaderboard file of this object.
        objects.Pending: The branch holds uncommitted changes.
    """
    qid = qid.upper()
    with objects.lock:
        head, runs = _read(qid)
        if any(run["run_qid"] == run_qid for run in runs):
            return head
        added = {"run_qid": run_qid, "added_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "added_by": objects.pseudonym(by)}
        return _write(qid, [*runs, added], f"{qid}: add run {run_qid} to the leaderboard", "leaderboard-add", by)


def remove(qid: str, run_qid: str, *, by: int | None = None) -> str:
    """Record that the run ``run_qid`` is no longer on the leaderboard of the benchmark object ``qid``.

    Args:
        qid: QID of the final benchmark's object.
        run_qid: QID of the model run.
        by: Id of the user who removes it (commit metadata only), or None.

    Returns:
        The head commit; when the run is not recorded, nothing is written.

    Raises:
        MalformedObject: The existing file is not a leaderboard file of this object.
        objects.Pending: The branch holds uncommitted changes.
    """
    qid = qid.upper()
    with objects.lock:
        head, runs = _read(qid)
        kept = [run for run in runs if run["run_qid"] != run_qid]
        if len(kept) == len(runs):
            return head
        return _write(qid, kept, f"{qid}: remove run {run_qid} from the leaderboard", "leaderboard-remove", by)
