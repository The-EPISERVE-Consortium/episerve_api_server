"""QIDs that two different names could share.

The QID of a card, scenario card, publication, model or downloaded dataset is the SHA-256 of a name reduced
to 13 digits, so all of them live in one number space and two different names can, very rarely, give the
same QID. Each writer checks its own repository for an object with that QID; this checks the catalog for an
entry of another kind, so a new object does not take over another object's catalog entry. The sync flows
check again before they update an entry.
"""

import logging

from app.clients import ckan
from app.pathogen_cards.edit import Conflict

log = logging.getLogger(__name__)


def check_free(qid: str, kind: str) -> None:
    """Refuse a new object of ``kind`` whose QID is the catalog entry of another kind.

    A catalog that cannot be reached is not an error here: the check is best effort, and the sync
    refuses to overwrite the entry anyway.

    Raises:
        Conflict: The catalog has an entry with this QID and another ``dataset_type``.
    """
    try:
        found = ckan.entry_kind(qid)
    except Exception as e:      # noqa: BLE001
        log.warning("Could not ask the catalog whether %s is taken: %s", qid, e)
        return
    if found and found != kind:
        raise Conflict(f"The QID {qid} is already the catalog entry of a {found}: two different names give the "
                       f"same QID. Nothing was written; use another name (for a publication another id).")
