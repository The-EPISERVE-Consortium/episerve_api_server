"""The fetcher for external full-text files: public addresses only, bounded in size and time."""

import gzip

import httpx
import pytest

from app.publications.fulltext.fetch import Refused, fetch

PUBLIC = "93.184.216.34"


def resolver(table):
    def resolve(host, port, *args, **kwargs):
        return [(2, 1, 6, "", (a, port)) for a in table.get(host, [PUBLIC])]
    return resolve


class Stream(httpx.SyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    def __iter__(self):
        yield from self.chunks


def transport(handler):
    seen = []

    def handle(request):
        seen.append(request)
        return handler(request)
    return httpx.MockTransport(handle), seen


def ok(data=b"hello", headers=None):
    return lambda request: httpx.Response(200, headers=headers or {}, stream=Stream([data]))


@pytest.mark.parametrize("address", ["127.0.0.1", "10.43.0.1", "169.254.169.254", "::1", "fd00::1", "::ffff:10.0.0.1"])
def test_refuses_non_public(address):
    t, seen = transport(ok())
    with pytest.raises(Refused):
        fetch("https://example.org/a", transport=t, resolve=resolver({"example.org": [address]}))
    assert seen == []


def test_refuses_mixed_records():
    t, seen = transport(ok())
    with pytest.raises(Refused):
        fetch("https://example.org/a", transport=t, resolve=resolver({"example.org": [PUBLIC, "10.0.0.1"]}))
    assert seen == []


def test_refuses_redirect_to_private():
    t, seen = transport(lambda r: httpx.Response(302, headers={"location": "http://internal/"}))
    with pytest.raises(Refused):
        fetch("https://example.org/a", transport=t, resolve=resolver({"internal": ["10.0.0.5"]}))
    assert len(seen) == 1


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://x/a", "not a url"])
def test_refuses_scheme(url):
    t, seen = transport(ok())
    with pytest.raises(Refused):
        fetch(url, transport=t, resolve=resolver({}))
    assert seen == []


def test_connects_to_the_checked_address():
    t, seen = transport(ok())
    got = fetch("https://example.org/a?b=1", transport=t, resolve=resolver({}))
    assert got.url == "https://example.org/a?b=1" and got.data == b"hello"
    assert seen[0].url.host == PUBLIC
    assert seen[0].headers["host"] == "example.org"
    assert seen[0].extensions["sni_hostname"] == "example.org"


def test_size_limit():
    yielded = []

    def endless():
        while True:
            yielded.append(1)
            yield b"x" * 512
    t, _ = transport(lambda r: httpx.Response(200, stream=Stream(endless())))
    with pytest.raises(Refused):
        fetch("https://example.org/a", max_bytes=1000, transport=t, resolve=resolver({}))
    assert len(yielded) < 10


def test_size_limit_applies_to_the_unpacked_body():
    t, _ = transport(ok(gzip.compress(b"0" * 100_000), {"content-encoding": "gzip"}))
    with pytest.raises(Refused):
        fetch("https://example.org/a", max_bytes=1000, transport=t, resolve=resolver({}))


def test_gzip_is_unpacked():
    t, _ = transport(ok(gzip.compress(b"<html>paper</html>"), {"content-encoding": "gzip"}))
    assert fetch("https://example.org/a", transport=t, resolve=resolver({})).data == b"<html>paper</html>"


def test_deadline():
    now = [0.0]

    def drip():
        for _ in range(10):
            now[0] += 30
            yield b"x"
    t, _ = transport(lambda r: httpx.Response(200, stream=Stream(drip())))
    with pytest.raises(Refused):
        fetch("https://example.org/a", deadline_s=60, clock=lambda: now[0], transport=t, resolve=resolver({}))


def test_redirect_limit():
    t, seen = transport(lambda r: httpx.Response(302, headers={"location": "/again"}))
    with pytest.raises(Refused):
        fetch("https://example.org/a", transport=t, resolve=resolver({}))
    assert len(seen) == 6


def test_cookies_survive_a_redirect():
    def handler(request):
        if request.url.path == "/a":
            return httpx.Response(302, headers={"location": "/b", "set-cookie": "s=1; Path=/"})
        return httpx.Response(200, stream=Stream([request.headers.get("cookie", "").encode()]))
    t, _ = transport(handler)
    assert fetch("https://example.org/a", transport=t, resolve=resolver({})).data == b"s=1"


@pytest.mark.parametrize("status", [403, 404, 500])
def test_other_statuses_are_refused(status):
    t, _ = transport(lambda r: httpx.Response(status))
    with pytest.raises(Refused):
        fetch("https://example.org/a", transport=t, resolve=resolver({}))


def test_network_errors_are_refused():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)
    t, _ = transport(handler)
    with pytest.raises(Refused):
        fetch("https://example.org/a", transport=t, resolve=resolver({}))
