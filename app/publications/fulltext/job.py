"""Fetch the full text of a new publication in the background and commit it next to its fdo.json.

The files are not listed in the fdo.json: DOIP does not serve them and the catalog does not know them.
"""

from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from app.publications import store
from app.publications.fulltext import sources

log = logging.getLogger(__name__)

# one at a time: a file is held in memory while it is checked and uploaded, and the pod has 512 Mi
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="fulltext")
_stopping = threading.Event()


def shutdown() -> None:
    """Called when the server stops: drop the queued jobs and start no new commit.

    A process killed between an upload and its commit leaves uncommitted files, and the store refuses every
    publication write while there are any.
    """
    _stopping.set()
    _executor.shutdown(wait=False, cancel_futures=True)


def run(qid: str, doi: str, title: str, user) -> str | None:
    """Find and store the full text; the commit id, or None when nothing was stored. Never raises."""
    from app.publications.actions import _lock      # actions imports this module
    try:
        found = sources.find(doi, title)
        if not found:
            log.info("%s: no full text found for %s", qid, doi)
            return None
        metadata = {"episerve_user": user.name, "episerve_user_id": str(user.id), "operation": "fulltext",
                    **{f"source_{kind}": file.url for kind, file in found.items()}}
        files = {kind: file.data for kind, file in found.items()}
        with _lock:
            if _stopping.is_set():
                log.info("%s: the server is stopping; its full text is not stored", qid)
                return None
            if store.read_raw(qid, store.head()) is None:
                log.info("%s: deleted while its full text was downloaded; nothing stored", qid)
                return None
            return store.write_fulltext(qid, files, f"{qid}: fulltext ({user.name})", metadata)
    except Exception:   # noqa: BLE001 -- a background job: the publication stands without its full text
        log.warning("%s: the full text could not be stored", qid, exc_info=True)
        return None


def enqueue(qid: str, doi: str, title: str, user) -> None:
    """Queue ``run``. Never raises: the publication is committed already."""
    try:
        _executor.submit(run, qid, doi, title, user)
    except Exception:   # noqa: BLE001
        log.warning("%s: the full-text download could not be queued", qid, exc_info=True)
