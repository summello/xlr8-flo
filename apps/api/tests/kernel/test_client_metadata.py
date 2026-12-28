"""E30-S14 P3: the client document fetch refuses anything that could reach inside. No network."""

import contextlib
import http.client
import json
import socket
import threading
import time

import pytest

from flo.kernel import client_metadata as module
from flo.kernel.ports.client_metadata import ClientMetadataError

URL = "https://assistant.example/client.json"
DOCUMENT = {
    "client_id": URL,
    "client_name": "Desk",
    "redirect_uris": ["http://127.0.0.1:1/cb"],
}


class FakeConnection:
    status = 200
    body = json.dumps(DOCUMENT).encode()
    made: list[tuple[str, str]] = []

    def __init__(self, host, address, ends_at):
        self.made.append((host, address))
        self.sock = None

    def request(self, method, target, headers):
        self.target = target

    def getresponse(self):
        return self

    def read(self, amount):
        return self.body[:amount]

    def close(self):
        pass


@pytest.fixture
def net(monkeypatch):
    answers = {"assistant.example": ["93.184.215.14"]}

    def getaddrinfo(host, port, **_):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in answers[host]]

    FakeConnection.made = []
    FakeConnection.status, FakeConnection.body = 200, json.dumps(DOCUMENT).encode()
    monkeypatch.setattr(module.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(module, "_Pinned", FakeConnection)
    return answers


def refused(url=URL):
    with pytest.raises(ClientMetadataError):
        module.HttpsClientMetadata().fetch(url)


def test_a_good_document_is_read_from_the_checked_address_and_kept(net):
    fetcher = module.HttpsClientMetadata()
    assert fetcher.fetch(URL).client_name == "Desk"
    assert fetcher.fetch(URL).redirect_uris == ("http://127.0.0.1:1/cb",)
    assert FakeConnection.made == [("assistant.example", "93.184.215.14")]


def test_a_public_ipv6_address_is_used(net):
    net["assistant.example"] = ["2606:2800:21f:cb07:6820:80da:af6b:8b2c"]
    assert module.HttpsClientMetadata().fetch(URL).client_name == "Desk"


@pytest.mark.parametrize(
    "addresses",
    [
        ["10.0.0.1"],
        ["127.0.0.1"],
        ["169.254.169.254"],
        ["192.168.1.1"],
        ["100.64.0.1"],
        ["0.0.0.0"],
        ["224.0.0.1"],
        ["::1"],
        ["fe80::1"],
        ["fd00::1"],
        ["::ffff:127.0.0.1"],
        ["64:ff9b::a9fe:a9fe"],  # each of these stands for 169.254.169.254
        ["::a9fe:a9fe"],
        ["::ffff:0:a9fe:a9fe"],
        ["2002:a9fe:a9fe::1"],
        ["fec0::1"],
        ["93.184.215.14", "10.0.0.1"],
        [],
    ],
)
def test_an_address_that_is_not_public_is_never_connected_to(net, addresses):
    net["assistant.example"] = addresses
    refused()
    assert FakeConnection.made == []


@pytest.mark.parametrize(
    "url",
    [
        "http://assistant.example/c",
        "https://assistant.example:8443/c",
        "https://user@assistant.example/c",
        "https://assistant.example/c#f",
        "https://assistant.example",
        "https://assistant.example/",
        "https:///c",
        "https://assistant.example/a b",
        "https://assistant.example/" + "x" * 2048,
        "urn:client",
    ],
)
def test_a_malformed_client_id_is_refused(net, url):
    refused(url)
    assert FakeConnection.made == []


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (302, json.dumps(DOCUMENT).encode()),
        (404, b"{}"),
        # Still good JSON where it is cut, so only its size refuses it.
        (200, json.dumps(DOCUMENT).encode() + b" " * module.MAX_BYTES),
        (200, json.dumps(DOCUMENT | {"client_id": "https://other.example/c"}).encode()),
        (200, json.dumps(DOCUMENT | {"redirect_uris": []}).encode()),
        (200, json.dumps({k: v for k, v in DOCUMENT.items() if k != "client_name"}).encode()),
        (200, b"not json"),
        (200, b"[" * 60000),
        (200, b"[]"),
    ],
)
def test_a_bad_answer_is_refused_and_not_kept(net, status, body):
    FakeConnection.status, FakeConnection.body = status, body
    fetcher = module.HttpsClientMetadata()
    for _ in range(2):
        with pytest.raises(ClientMetadataError):
            fetcher.fetch(URL)
    assert len(FakeConnection.made) == 2


def test_the_socket_goes_to_the_checked_address(monkeypatch):
    dialled = []

    def create_connection(address, timeout):
        dialled.append((address, timeout))
        raise OSError("no network in tests")

    monkeypatch.setattr(module.socket, "create_connection", create_connection)
    connection = module._Pinned("assistant.example", "93.184.215.14", time.monotonic() + 5)
    assert connection._tls.minimum_version == module.ssl.TLSVersion.TLSv1_2
    with pytest.raises(OSError):
        connection.connect()
    ((address, timeout),) = dialled
    assert address == ("93.184.215.14", 443) and 4 < timeout <= 5


def test_a_slow_name_lookup_ends_at_the_deadline_and_slow_ones_do_not_pile_up(net, monkeypatch):
    answers = threading.Event()
    started = []

    def getaddrinfo(*_, **__):
        started.append(1)
        answers.wait(30)
        return []

    monkeypatch.setattr(module.socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(module, "TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(module, "_LOOKUPS", threading.BoundedSemaphore(2))
    began = time.monotonic()
    try:
        for _ in range(5):
            refused()
        assert time.monotonic() - began < 2
        assert len(started) == 2  # the rest were refused without another thread
    finally:
        answers.set()
    assert FakeConnection.made == []


@pytest.mark.parametrize("greeting", [b"", b"\x16\x03\x03\x40\x00"])
def test_a_slow_connection_and_a_slow_handshake_share_one_deadline(monkeypatch, greeting):
    """Then the other end says nothing, or sends its first message one byte at a time."""
    ours, theirs = socket.socketpair()
    stop = threading.Event()

    def drip():
        with contextlib.suppress(OSError):
            theirs.sendall(greeting)
            while greeting and not stop.wait(0.02):
                theirs.sendall(b"\0")

    def create_connection(address, timeout):
        time.sleep(0.8)
        ours.settimeout(timeout)
        return ours

    monkeypatch.setattr(module.socket, "create_connection", create_connection)
    server = threading.Thread(target=drip)
    server.start()
    began = time.monotonic()
    try:
        with pytest.raises(OSError):
            module._download("assistant.example", "93.184.215.14", "/c", began + 1)
        assert time.monotonic() - began < 1.6
    finally:
        stop.set()
        server.join()
        theirs.close()


@pytest.mark.parametrize(
    "head",
    [
        b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\nConnection: close\r\n\r\n",
        b"HTTP/1.0 200 OK\r\n\r\n",
    ],
    ids=["keep-alive", "connection-close", "http-1.0"],
)
def test_a_slow_body_ends_at_the_deadline(monkeypatch, head):
    """After the handshake: a body that drips past the deadline is refused, not returned.

    The answer cannot switch the deadline off by saying that it closes the connection.
    """
    ours, theirs = socket.socketpair()
    stop = threading.Event()

    class Plain(module._Pinned):
        def connect(self):
            ours.settimeout(5)
            self.sock = ours

    def drip():
        with contextlib.suppress(OSError):
            theirs.recv(4096)
            theirs.sendall(head)
            ends = time.monotonic() + 4  # so that a deadline that does nothing fails, not hangs
            while time.monotonic() < ends and not stop.wait(0.02):
                theirs.sendall(b" ")
            theirs.shutdown(socket.SHUT_RDWR)

    monkeypatch.setattr(module, "_Pinned", Plain)
    server = threading.Thread(target=drip)
    server.start()
    began = time.monotonic()
    try:
        with pytest.raises((OSError, http.client.HTTPException)):
            module._download("assistant.example", "93.184.215.14", "/c", began + 0.3)
        assert time.monotonic() - began < 2
    finally:
        stop.set()
        server.join()
        theirs.close()


def test_the_cache_holds_no_more_than_its_size(net, monkeypatch):
    monkeypatch.setattr(module, "CACHE_SIZE", 2)
    fetcher = module.HttpsClientMetadata()
    for number in range(3):
        url = f"https://assistant.example/{number}"
        FakeConnection.body = json.dumps(DOCUMENT | {"client_id": url}).encode()
        fetcher.fetch(url)
    assert len(fetcher._cache) == 2
