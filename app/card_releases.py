"""The published versions of pathogen and scenario cards. Both kinds of card share these rules.

A card is edited in place. Publishing freezes its current state as a version (``1.0``, ``1.1``, ``2.0``) in two
commits: the card is committed marked ``published`` with its version, then that commit and the SHA-256 of the card
file are recorded in the card's metadata record as ``profile.episerveReleases``. Later edits make the card at the
head a draft again and leave the versions as they are. A version can be withdrawn; it stays readable.

The list is read from the record at the head, never from the record as it was at an older commit.
"""

from __future__ import annotations

import copy
import hashlib
import re
from typing import Callable

from app.pathogen_cards.edit import EditError, NotFound, now

KEY = "episerveReleases"
_VERSION = re.compile(r"^(\d+)\.(\d+)$")


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def clean(value) -> list[dict]:
    """The well-formed entries of a stored list of releases, oldest first."""
    if not isinstance(value, list):
        return []
    return [r for r in value if isinstance(r, dict)
            and isinstance(r.get("version"), str) and _VERSION.match(r["version"])
            and all(isinstance(r.get(k), str) and r[k] for k in ("commit", "sha256"))]


def of(fdo) -> list[dict]:
    return clean(_dict(_dict(fdo).get("profile")).get(KEY))


def _number(version: str) -> tuple[int, int]:
    major, minor = _VERSION.match(version).groups()
    return int(major), int(minor)


def latest(releases: list[dict]) -> dict | None:
    """The highest version that is not withdrawn, or None."""
    return max((r for r in releases if not r.get("withdrawn")), key=lambda r: _number(r["version"]), default=None)


def next_version(releases: list[dict], bump: str) -> str:
    """The number of the next version. Withdrawn versions count: a number is never used twice."""
    if not releases:
        return "1.0"
    major, minor = max(_number(r["version"]) for r in releases)
    return f"{major + 1}.0" if bump == "major" else f"{major}.{minor + 1}"


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def of_content(releases: list[dict], commit: str, data: bytes) -> dict | None:
    """The version that this content is, by its commit or its checksum, or None for a working state."""
    digest = sha256(data)
    return next((r for r in releases if r["commit"] == commit or r["sha256"] == digest), None)


def status_of(release: dict | None) -> str:
    if release is None:
        return "draft"
    return "withdrawn" if release.get("withdrawn") else "published"


def without_releases(profile) -> dict:
    return {k: v for k, v in _dict(profile).items() if k != KEY}


def content_of(card) -> dict:
    """The card without the header the server keeps: two states with equal content are the same card."""
    return {k: v for k, v in _dict(card).items() if k != "card"}


def publish(card: dict, fdo: dict, raw: bytes, head: str, bump: str, *,
            check: Callable[[dict, dict], list[dict]],
            commit: Callable[[dict, dict, bytes, str, str], tuple[str, bytes]],
            dry_run: bool) -> dict:
    """Publish the card as it is at ``head``. The caller holds the card's lock.

    Args:
        card, fdo, raw, head: the card and its record at the head, the card file's bytes and the head commit.
        bump: ``minor`` or ``major``; the first version is 1.0 either way.
        check: raises when the marked card may not be published; returns the issues (warnings) otherwise.
        commit: ``commit(card, fdo, raw_read, operation, note) -> (commit id, card bytes stored)``.
    Returns:
        ``card``, ``fdo``, ``release``, ``issues`` and ``published`` (False: it was published already).
    """
    releases = of(fdo)
    digest = sha256(raw)
    same = next((r for r in releases if r["sha256"] == digest), None)
    if same is not None:
        if same.get("withdrawn"):
            raise EditError(f"This is version {same['version']}, which was withdrawn. Change the card first; "
                            "the corrected card is published as a new version.")
        return {"card": card, "fdo": fdo, "release": same, "issues": [], "published": False}

    header = _dict(card.get("card"))
    pending = header.get("status") == "published" and isinstance(header.get("card_version"), str) \
        and _VERSION.match(header["card_version"]) and header["card_version"] not in {r["version"] for r in releases}
    version = header["card_version"] if pending else next_version(releases, bump)
    marked = copy.deepcopy(card)
    marked["card"] = {"card_version": version, "status": "published"}
    issues = check(marked, fdo)
    release = {"version": version, "commit": head, "sha256": digest, "published_at": now()}
    if dry_run:
        return {"card": marked, "fdo": fdo, "release": release, "issues": issues, "published": True}

    if not pending:     # pending: an earlier attempt committed the card and failed before recording the version
        fdo = copy.deepcopy(fdo)
        fdo.setdefault("kernel", {})["modified"] = now()
        release["commit"], raw = commit(marked, fdo, raw, "publish", version)
        release["sha256"] = sha256(raw)
    recorded = copy.deepcopy(fdo)
    recorded.setdefault("profile", {})[KEY] = [*releases, release]
    recorded.setdefault("kernel", {})["modified"] = release["published_at"]
    commit(marked, recorded, raw, "release", version)
    return {"card": marked, "fdo": recorded, "release": release, "issues": issues, "published": True}


def withdraw(fdo: dict, version: str, reason: str) -> dict:
    """A copy of the record with that version marked as withdrawn."""
    if not isinstance(reason, str) or not reason.strip():
        raise EditError("Say why the version is withdrawn.")
    releases = copy.deepcopy(of(fdo))
    release = next((r for r in releases if r["version"] == version), None)
    if release is None:
        raise NotFound(f"The card has no published version {version}.")
    if release.get("withdrawn"):
        raise EditError(f"Version {version} is withdrawn already: {_dict(release['withdrawn']).get('reason', '')}")
    release["withdrawn"] = {"at": now(), "reason": reason.strip()}
    result = copy.deepcopy(fdo)
    result["profile"][KEY] = releases
    result.setdefault("kernel", {})["modified"] = release["withdrawn"]["at"]
    return result
