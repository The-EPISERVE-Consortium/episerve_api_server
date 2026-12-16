"""Errors shared by the benchmark and leaderboard actions."""


class NotFound(LookupError):
    """The benchmark, entry, run or dataset does not exist (or is not available for this action)."""


class Conflict(Exception):
    """The request conflicts with the current state (for example the run is already on the board)."""


class Forbidden(Exception):
    """The user may not do this to this benchmark (for example finalize a draft someone else created)."""


class NotDraft(Conflict):
    """The benchmark is final or retired and cannot be changed."""


class InvalidDraft(ValueError):
    """The content of a draft cannot be written as an object (it does not meet its spec, or has no owner)."""


class MalformedObject(Conflict, ValueError):
    """A file stored for a benchmark object is not what it should be; it is left as it is."""


class MissingObject(Conflict, LookupError):
    """The benchmark's object is not in lakeFS."""
