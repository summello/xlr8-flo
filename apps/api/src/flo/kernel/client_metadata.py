"""Client ID Metadata Documents over stdlib HTTPS, safe against SSRF (E30-S14 P3)."""

from __future__ import annotations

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


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    mapped = getattr(ip, "ipv4_mapped", None)
    ip = mapped or ip
    return ip.is_global and not ip.is_multicast


def _resolve(host: str) -> str:
    """One lookup; every answer must be public. The connection is then made to the address."""
    found = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    addresses = [str(entry[4][0]) for entry in found]
    if not addresses or not all(_public(address) for address in addresses):
        raise ClientMetadataError("address is not public")
    return addresses[0]


class _Pinned(http.client.HTTPSConnection):
    """TLS for the original name over a socket to the address already checked."""

    def __init__(self, host: str, address: str) -> None:
        super().__init__(host, 443, timeout=TIMEOUT_SECONDS)
        self._address = address
        self._tls = ssl.create_default_context()

    def connect(self) -> None:
        raw = socket.create_connection((self._address, 443), TIMEOUT_SECONDS)
        self.sock = self._tls.wrap_socket(raw, server_hostname=self.host)


def _download(host: str, address: str, target: str) -> bytes:
    connection = _Pinned(host, address)

    def abort() -> None:
        if connection.sock is not None:
            connection.sock.shutdown(socket.SHUT_RDWR)

    # The socket timeout is per read; this ends a server that answers a byte at a time.
    deadline = threading.Timer(TIMEOUT_SECONDS, abort)
    deadline.start()
    try:
        connection.request("GET", target, headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:  # a redirect is not followed
            raise ClientMetadataError("unexpected status")
        body = response.read(MAX_BYTES + 1)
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
            data = json.loads(_download(host, _resolve(host), target))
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
