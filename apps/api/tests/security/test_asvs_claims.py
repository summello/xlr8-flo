"""E19-S02: cheap checks behind `pass` rows of docs/security/asvs-l2.md."""

import asyncio
import re
from pathlib import Path

import h11
import httpx
import pytest

from flo.api.health import app
from flo.api.origin_auth import get_origin_settings
from flo.kernel.config import Settings

ROOT = Path(__file__).resolve().parents[4]

# Dynamic execution, shells and unsafe deserialisation (ASVS 1.2.5, 1.3.2, 1.5.2).
API_SINKS = re.compile(
    r"^\s*(?:import|from)\s+(?:subprocess|pickle|marshal|shelve|yaml)\b"
    r"|(?<![\w.])(?:eval|exec)\(|\bos\.(?:system|popen)\(",
    re.MULTILINE,
)
# Raw HTML, string-to-code and cross-window messaging (ASVS 3.2.2, 3.5.5, 1.3.2).
WEB_SINKS = re.compile(
    r"dangerouslySetInnerHTML|\.(?:inner|outer)HTML\s*=|insertAdjacentHTML|document\.write\("
    r"|(?<![\w.])eval\(|new Function\(|postMessage\(|addEventListener\(\s*[\"']message[\"']"
)


def sinks(pattern: re.Pattern[str], directory: Path, *suffixes: str) -> list[str]:
    return [
        str(path.relative_to(directory))
        for path in sorted(directory.rglob("*"))
        if path.suffix in suffixes
        and ".test." not in path.name
        and pattern.search(path.read_text(encoding="utf-8"))
    ]


def test_api_source_has_no_dynamic_execution_or_unsafe_deserialisation():
    assert sinks(API_SINKS, ROOT / "apps/api/src", ".py") == []


def test_web_source_has_no_raw_html_eval_or_post_message():
    assert sinks(WEB_SINKS, ROOT / "apps/web/src", ".ts", ".tsx") == []


@pytest.mark.parametrize("line", ["import pickle", "    eval(value)", "os.system(command)"])
def test_the_api_sink_scan_bites(tmp_path, line):
    (tmp_path / "planted.py").write_text(line + "\n", encoding="utf-8")
    assert sinks(API_SINKS, tmp_path, ".py") == ["planted.py"]


@pytest.mark.parametrize("line", ["<div dangerouslySetInnerHTML={x} />", "node.innerHTML = x"])
def test_the_web_sink_scan_bites(tmp_path, line):
    (tmp_path / "planted.tsx").write_text(line + "\n", encoding="utf-8")
    assert sinks(WEB_SINKS, tmp_path, ".tsx") == ["planted.tsx"]


def test_trace_is_refused_and_api_documentation_is_not_served():
    """ASVS 13.4.4, 13.4.5."""
    secret = "A" * 43
    app.dependency_overrides[get_origin_settings] = lambda: Settings(ORIGIN_SHARED_SECRET=secret)

    async def scenario():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
            headers = {"X-FLO-Origin-Secret": secret}
            assert (await client.request("TRACE", "/healthz", headers=headers)).status_code == 405
            for path in ("/docs", "/redoc", "/openapi.json"):
                assert (await client.get(path, headers=headers)).status_code == 404

    try:
        asyncio.run(scenario())
    finally:
        app.dependency_overrides.pop(get_origin_settings)


def test_the_server_parser_refuses_ambiguous_message_lengths():
    """ASVS 4.2.1: uvicorn parses with h11; two different lengths are never accepted."""
    connection = h11.Connection(h11.SERVER)
    connection.receive_data(
        b"POST / HTTP/1.1\r\nHost: x\r\nContent-Length: 1\r\nContent-Length: 2\r\n\r\n"
    )
    with pytest.raises(h11.RemoteProtocolError):
        connection.next_event()
