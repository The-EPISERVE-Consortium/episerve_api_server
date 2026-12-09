"""A short-lived cache of finished JSON answers.

The catalog lists are cached after reading (``app.clients.ckan``); this keeps the validated and serialized
answer too, so that a burst of requests neither reads nor validates ~1000 records again.
"""

import threading
import time
from collections.abc import Callable

from fastapi import Response
from pydantic import TypeAdapter

_cache: dict[str, tuple[float, bytes]] = {}
_lock = threading.Lock()


_values: dict[tuple, tuple[float, object]] = {}


def clear_cache() -> None:
    """Forget every cached answer (for tests)."""
    with _lock:
        _cache.clear()
        _values.clear()


def cached_call(key: tuple, build: Callable[[], object], seconds: float, max_entries: int = 256):
    """``build()`` reused for ``seconds`` under ``key``; for answers whose key comes from the request.

    At most ``max_entries`` keys are kept (the oldest is dropped), so that many different requests cannot fill the
    memory. The result is shared between callers and must not be changed. ``build`` runs outside the lock; what it
    raises is not cached.
    """
    now = time.monotonic()
    with _lock:
        hit = _values.get(key)
    if hit is not None and now - hit[0] < seconds:
        return hit[1]
    value = build()
    with _lock:
        _values.pop(key, None)
        _values[key] = (now, value)
        while len(_values) > max_entries:
            del _values[next(iter(_values))]
    return value


def cached_json(key: str, build: Callable[[], object], model, seconds: float, headers: dict | None = None) -> Response:
    """The JSON answer of ``build()`` as the response model ``model`` (e.g. ``list[Dataset]``) shows it.

    Reused for ``seconds``. ``build`` runs outside the lock and its failures are not cached.
    """
    now = time.monotonic()
    with _lock:
        hit = _cache.get(key)
    if hit is None or now - hit[0] >= seconds:
        adapter = TypeAdapter(model)
        body = adapter.dump_json(adapter.validate_python(build()), by_alias=True)
        with _lock:
            _cache[key] = (now, body)
    else:
        body = hit[1]
    return Response(content=body, media_type="application/json", headers=headers)
