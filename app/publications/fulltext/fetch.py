"""Download a file from an external URL, from public addresses only and bounded in size and time.

The server runs inside the cluster and the URLs come from external pages and APIs, so every URL, including
every redirect target, is resolved here, checked, and then connected to by the checked address (with the
original Host header and SNI). A second DNS answer cannot change the target.
"""

from __future__ import annotations

import ipaddress
import socket
import time
import zlib
from dataclasses import dataclass

import httpx

MAX_BYTES = 50 * 1024 * 1024
MAX_REDIRECTS = 5
TIMEOUT = httpx.Timeout(20, connect=10)
USER_AGENT = "episerve-api-server (https://api.episerve.zib.de)"


@dataclass(frozen=True)
class Fetched:
    url: str            # after redirects
    content_type: str
    data: bytes


class Refused(Exception):
    """The file was not fetched: address, scheme, status, size, time or a network error."""


def _public_address(host: str, port: int, resolve) -> str:
    addresses = [info[4][0] for info in resolve(host, port, type=socket.SOCK_STREAM)]
    if not addresses:
        raise Refused(f"{host} has no address")
    for text in addresses:
        address = ipaddress.ip_address(text.split("%")[0])
        address = getattr(address, "ipv4_mapped", None) or address
        if not address.is_global or address.is_multicast:
            raise Refused(f"{host} resolves to the non-public address {text}")
    return addresses[0]


def _body(response: httpx.Response, max_bytes: int, check_time) -> bytes:
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding in ("gzip", "x-gzip", "deflate"):
        unpack = zlib.decompressobj(47)         # gzip or zlib, by header
    elif encoding in ("", "identity"):
        unpack = None
    else:
        raise Refused(f"unsupported content encoding {encoding}")
    data = bytearray()
    for chunk in response.iter_raw():
        check_time()
        # max_length bounds what one chunk may unpack to, so a compression bomb is never held in memory
        data += unpack.decompress(chunk, max_bytes + 1 - len(data)) if unpack else chunk
        if len(data) > max_bytes:
            raise Refused(f"larger than {max_bytes} bytes")
    return bytes(data)


def fetch(url: str, *, max_bytes: int = MAX_BYTES, deadline_s: float = 60, transport=None,
          resolve=socket.getaddrinfo, clock=time.monotonic) -> Fetched:
    """GET ``url``, following up to MAX_REDIRECTS redirects. Raises Refused for every failure."""
    end = clock() + deadline_s

    def check_time():
        if clock() > end:
            raise Refused(f"took longer than {deadline_s} s")

    cookies = httpx.Cookies()
    try:
        target = httpx.URL(url)
        with httpx.Client(transport=transport, timeout=TIMEOUT, trust_env=False,
                          # no reuse: two hosts can share an address, and a connection carries one SNI
                          limits=httpx.Limits(max_keepalive_connections=0)) as client:
            for _ in range(MAX_REDIRECTS + 1):
                check_time()
                if target.scheme not in ("http", "https") or not target.host or target.userinfo:
                    raise Refused(f"not a plain http(s) URL: {target}")
                port = target.port or (443 if target.scheme == "https" else 80)
                address = _public_address(target.host, port, resolve)
                named = httpx.Request("GET", target, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
                cookies.set_cookie_header(named)
                pinned = httpx.Request("GET", target.copy_with(host=address), headers=named.headers,
                                       extensions={"sni_hostname": target.host, "timeout": TIMEOUT.as_dict()})
                response = client.send(pinned, stream=True)
                try:
                    response.request = named            # cookies belong to the name, not the address
                    cookies.extract_cookies(response)
                    if response.is_redirect and "location" in response.headers:
                        target = target.join(response.headers["location"])
                        continue
                    if response.status_code != 200:
                        raise Refused(f"{target} answered {response.status_code}")
                    return Fetched(str(target), response.headers.get("content-type", ""),
                                   _body(response, max_bytes, check_time))
                finally:
                    response.close()
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, zlib.error) as e:
        raise Refused(f"{url}: {e}") from e
    raise Refused(f"{url}: more than {MAX_REDIRECTS} redirects")
