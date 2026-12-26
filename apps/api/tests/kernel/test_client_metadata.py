"""E30-S14 P3: the client document fetch refuses anything that could reach inside. No network."""

import json
import socket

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

    def __init__(self, host, address):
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
        (200, json.dumps(DOCUMENT | {"padding": "x" * module.MAX_BYTES}).encode()),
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
    with pytest.raises(OSError):
        module._Pinned("assistant.example", "93.184.215.14").connect()
    assert dialled == [(("93.184.215.14", 443), 5.0)]


def test_the_cache_holds_no_more_than_its_size(net, monkeypatch):
    monkeypatch.setattr(module, "CACHE_SIZE", 2)
    fetcher = module.HttpsClientMetadata()
    for number in range(3):
        url = f"https://assistant.example/{number}"
        FakeConnection.body = json.dumps(DOCUMENT | {"client_id": url}).encode()
        fetcher.fetch(url)
    assert len(fetcher._cache) == 2
