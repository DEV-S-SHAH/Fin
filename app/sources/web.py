"""Downloads from the open web, which is untrusted ground.

Only HTTPS on port 443, only to public addresses, with the checked address being
the one connected to (so DNS cannot change under us), every redirect checked
again, and size and time capped. SEC has its own client in :mod:`.sec`.
"""

from __future__ import annotations

import gzip
import http.client
import io
import ipaddress
import socket
import ssl
import time
import urllib.parse
import urllib.robotparser
from dataclasses import dataclass
from functools import lru_cache

#: Names the program, never the user.
USER_AGENT = "FinRAG-research/0.1"
_REDIRECTS = 4
_SOCKET_TIMEOUT = 8
_TOTAL_SECONDS = 30
_TLS = ssl.create_default_context()


class WebError(RuntimeError):
    """A page or file could not be fetched."""


@dataclass(frozen=True)
class Response:
    url: str  # after redirects
    status: int
    body: bytes


def _public_address(host: str) -> str:
    try:
        found = {info[4][0] for info in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)}
    except OSError as exc:
        raise WebError(f"cannot resolve {host}: {exc}") from exc
    for address in found:
        ip = ipaddress.ip_address(address.split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise WebError(f"refusing {host}: it points at a non-public address")
    return sorted(found, key=lambda a: ":" in a)[0]  # prefer IPv4


class _Pinned(http.client.HTTPSConnection):
    def connect(self) -> None:
        raw = socket.create_connection((_public_address(self.host), 443), _SOCKET_TIMEOUT)
        self.sock = _TLS.wrap_socket(raw, server_hostname=self.host)


def request(url: str, *, max_bytes: int, data: bytes | None = None,
            headers: dict[str, str] | None = None) -> Response:
    """GET, or POST when *data* is given. A POST is never redirected."""
    started = time.monotonic()
    for _ in range(_REDIRECTS + 1):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.port not in (None, 443) or parts.username:
            raise WebError(f"only plain https links are fetched: {url}")
        target = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        if parts.query:
            target += "?" + urllib.parse.quote(parts.query, safe="=&%:@!$'()*+,;/?-._~")
        connection = _Pinned(parts.hostname, timeout=_SOCKET_TIMEOUT)
        try:
            connection.request("POST" if data is not None else "GET", target, body=data,
                               headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip", **(headers or {})})
            response = connection.getresponse()
            location = response.getheader("Location")
            if response.status in (301, 302, 303, 307, 308) and location and data is None:
                url = urllib.parse.urljoin(url, location)
                continue
            body = bytearray()
            while piece := response.read1(65536):
                body += piece
                if len(body) > max_bytes:
                    raise WebError(f"too large: {url}")
                if time.monotonic() - started > _TOTAL_SECONDS:
                    raise WebError(f"too slow: {url}")
            if response.getheader("Content-Encoding") == "gzip":
                with gzip.GzipFile(fileobj=io.BytesIO(bytes(body))) as unzipped:
                    body = bytearray(unzipped.read(max_bytes + 1))
                if len(body) > max_bytes:
                    raise WebError(f"too large: {url}")
            return Response(url, response.status, bytes(body))
        except (OSError, EOFError, http.client.HTTPException, ValueError) as exc:
            raise WebError(f"could not fetch {url}: {exc}") from exc
        finally:
            connection.close()
    raise WebError(f"too many redirects: {url}")


@lru_cache(maxsize=256)
def _robots(host: str) -> urllib.robotparser.RobotFileParser:
    rules = urllib.robotparser.RobotFileParser()
    found = request(f"https://{host}/robots.txt", max_bytes=500_000)
    if found.status == 200:
        rules.parse(found.body.decode("utf-8", errors="replace").splitlines())
    elif found.status in (401, 403) or found.status >= 500:
        rules.disallow_all = True
    else:
        rules.allow_all = True
    return rules


def get_allowed(url: str, *, max_bytes: int) -> Response:
    """A GET that the site's robots.txt permits."""
    host = urllib.parse.urlsplit(url).hostname or ""
    if not _robots(host).can_fetch(USER_AGENT, url):
        raise WebError(f"{host} does not allow programs to fetch {url}")
    found = request(url, max_bytes=max_bytes)
    if found.status != 200:
        raise WebError(f"{url} answered {found.status}")
    return found
