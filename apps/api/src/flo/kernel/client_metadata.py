"""Client ID Metadata Documents over stdlib HTTPS, safe against SSRF (E30-S14 P3)."""

from __future__ import annotations

import contextlib
import http.client
import ipaddress
import json
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from flo.kernel.ports.client_metadata import ClientDocument, ClientMetadataError

TIMEOUT_SECONDS = 5.0
MAX_BYTES = 64 * 1024
MAX_URL = 2048
CACHE_SECONDS = 3600
CACHE_SIZE = 500
# The only IPv6 range given out for public use. The rest includes forms that stand for an IPv4
# address (NAT64, IPv4-compatible, IPv4-translated) and so could name an internal one.
_PUBLIC_V6 = ipaddress.ip_network("2000::/3")
# The system's name lookup cannot be interrupted, so a slow one is left behind on its own thread.
# This many may be under way, then further fetches are refused.
_LOOKUPS = threading.BoundedSemaphore(8)


def _left(ends_at: float) -> float:
    """Seconds until the one deadline of a whole fetch; past it, an OSError."""
    left = ends_at - time.monotonic()
    if left <= 0:
        raise TimeoutError("the fetch took too long")
    return left


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return ip.is_global and not ip.is_multicast and (ip.version == 4 or ip in _PUBLIC_V6)


def _lookup(host: str, ends_at: float) -> list[str]:
    found: list[str] = []

    def look() -> None:
        try:
            answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
            found.extend(str(entry[4][0]) for entry in answers)
        except (OSError, ValueError):  # ValueError: a name that cannot be encoded
            pass
        finally:
            _LOOKUPS.release()

    if not _LOOKUPS.acquire(blocking=False):
        raise ClientMetadataError("too many slow name lookups")
    thread = threading.Thread(target=look, daemon=True)
    try:
        thread.start()
    except RuntimeError:  # no thread to be had
        _LOOKUPS.release()
        raise ClientMetadataError("address could not be looked up") from None
    thread.join(_left(ends_at))
    _left(ends_at)
    return list(found)


def _resolve(host: str, ends_at: float) -> str:
    """One lookup; every answer must be public. The connection is then made to the address."""
    addresses = _lookup(host, ends_at)
    if not addresses or not all(_public(address) for address in addresses):
        raise ClientMetadataError("address is not public")
    return addresses[0]


class _Pinned(http.client.HTTPSConnection):
    """TLS for the original name over a socket to the address already checked."""

    def __init__(self, host: str, address: str, ends_at: float) -> None:
        super().__init__(host, 443, timeout=_left(ends_at))
        self._address = address
        self._ends_at = ends_at
        tls = ssl.create_default_context()
        tls.minimum_version = ssl.TLSVersion.TLSv1_2
        self._tls = tls

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), _left(self._ends_at))
        # Set before the handshake, so that the deadline can end a slow handshake too.
        self.sock = self._tls.wrap_socket(
            raw, server_hostname=self.host, do_handshake_on_connect=False
        )
        _left(self._ends_at)  # the timer may have fired just before there was a socket to end
        self.sock.do_handshake()


def _download(host: str, address: str, target: str, ends_at: float) -> bytes:
    connection = _Pinned(host, address, ends_at)
    held: socket.socket | None = None

    def abort() -> None:
        sock = connection.sock or held
        if sock is not None:
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    # A socket timeout is per read; this ends a server that answers a byte at a time.
    deadline = threading.Timer(_left(ends_at), abort)
    deadline.start()
    try:
        connection.request("GET", target, headers={"Accept": "application/json"})
        # An answer that closes the connection makes http.client forget the socket the body is
        # still read from, so it is kept here for the deadline.
        held = connection.sock
        response = connection.getresponse()
        if response.status != 200:  # a redirect is not followed
            raise ClientMetadataError("unexpected status")
        body = response.read(MAX_BYTES + 1)
        _left(ends_at)  # what was cut off is not an answer
    finally:
        deadline.cancel()
        connection.close()
    if len(body) > MAX_BYTES:
        raise ClientMetadataError("document is too large")
    return body


def _checked_address(client_id: str) -> tuple[str, str]:
    """(host, request target) of a well-formed client_id."""
    if len(client_id) > MAX_URL or not all("!" <= c <= "~" for c in client_id):
        raise ClientMetadataError("malformed address")
    parts = urlsplit(client_id)
    if (
        parts.scheme != "https"
        or "#" in client_id
        or "@" in parts.netloc
        or not parts.hostname
        or parts.port not in (None, 443)
        or parts.path in ("", "/")
    ):
        raise ClientMetadataError("address is not allowed")
    return parts.hostname, parts.path + (f"?{parts.query}" if parts.query else "")


class HttpsClientMetadata:
    """ponytail: the cache is per process; a shared one only if instances refetch too often."""

    def __init__(self) -> None:
        self._cache: dict[str, tuple[float, ClientDocument]] = {}
        self._lock = threading.Lock()

    def fetch(self, client_id: str) -> ClientDocument:
        with self._lock:
            kept = self._cache.get(client_id)
        if kept is not None and kept[0] > time.monotonic():
            return kept[1]
        try:
            host, target = _checked_address(client_id)
            ends_at = time.monotonic() + TIMEOUT_SECONDS
            data = json.loads(_download(host, _resolve(host, ends_at), target, ends_at))
        except (OSError, http.client.HTTPException, ValueError, RecursionError) as error:
            raise ClientMetadataError("document could not be read") from error
        document = _document(data, client_id)
        with self._lock:
            self._cache.pop(client_id, None)
            if len(self._cache) >= CACHE_SIZE:
                del self._cache[next(iter(self._cache))]
            self._cache[client_id] = (time.monotonic() + CACHE_SECONDS, document)
        return document


def _document(data: object, client_id: str) -> ClientDocument:
    if not isinstance(data, dict) or data.get("client_id") != client_id:
        raise ClientMetadataError("document names another client")
    name, uris = data.get("client_name"), data.get("redirect_uris")
    if (
        not isinstance(name, str)
        or not isinstance(uris, list)
        or not uris
        or not all(isinstance(uri, str) for uri in uris)
    ):
        raise ClientMetadataError("document is incomplete")
    return ClientDocument(name, tuple(uris))
