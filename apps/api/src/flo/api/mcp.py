"""The read-only MCP endpoint for customers' AI assistants (E30-S15).

One POST carries one JSON-RPC message and is answered with JSON, never a stream. Both the
2026-07-28 form (no handshake) and the `initialize` form of 2025-11-25 and 2025-06-18 are spoken.
"""

import asyncio
import base64
import binascii
import json
import logging
from dataclasses import dataclass
from typing import Annotated, Any, cast
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from flo.api import oauth
from flo.api.mcp_tools import TOOLS, Answer, Tool
from flo.kernel.audit.writer import (
    ActorKind,
    AuditActor,
    AuditConnection,
    Outcome,
    audit_event,
)
from flo.kernel.authz import public_route
from flo.kernel.email import APP_ORIGIN
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.session.assistants import AssistantAccess
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.kernel.throttle import ASSISTANT_CALLS, ASSISTANT_DAILY, refuse

_MODERN = "2026-07-28"
_OLDER = ("2025-11-25", "2025-06-18")
_VERSIONS = (_MODERN, *_OLDER)
_MAX_BODY = 64 * 1024
_META = "io.modelcontextprotocol/"
_SERVER = {"name": "XLR8 FLO", "version": "1.0.0"}
_CACHE = {"ttlMs": 3_600_000, "cacheScope": "private"}

WRONG_ARGUMENT = "One of the arguments is not valid. Check the tool's input schema."
NOT_FOUND = "Nothing was found with that id."
FAILED = "XLR8 FLO could not answer. Try again in a minute."
# The audit row's reason for each of them, and for an answer (AUD-002).
_REASONS = {
    "": "Read for an AI assistant",
    WRONG_ARGUMENT: "Wrong argument",
    NOT_FOUND: "Not found or not permitted",
    FAILED: "XLR8 FLO could not answer",
}

_logger = logging.getLogger(__name__)


def own_origin(request: Request) -> None:
    """No `Origin` is a program; a browser may call only from our own pages."""
    origin = request.headers.get("origin")
    if origin is not None and origin != APP_ORIGIN:
        raise ProblemError(ErrorCode.FORBIDDEN)


router = APIRouter(dependencies=[Depends(oauth.product_switch), Depends(own_origin)])


@dataclass(frozen=True, slots=True)
class _Person:
    """What `kernel.authz` reads of a session, for the length of one tool call (P3)."""

    identity_id: UUID
    org_id: UUID


class _Refused(Exception):
    def __init__(self, code: int, message: str, status: int = 400, data: object = None) -> None:
        super().__init__(message)
        self.code, self.message, self.status, self.data = code, message, status, data


def _error(request_id: object, refusal: _Refused) -> JSONResponse:
    error = {"code": refusal.code, "message": refusal.message}
    if refusal.data is not None:
        error["data"] = refusal.data
    return JSONResponse(
        {"jsonrpc": "2.0", "id": request_id, "error": error}, status_code=refusal.status
    )


async def _body(request: Request) -> bytes:
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > _MAX_BODY:
            raise ProblemError(ErrorCode.PAYLOAD_TOO_LARGE)
    return bytes(body)


def _message(body: bytes) -> dict[str, Any]:
    try:
        message = json.loads(body)
    except (ValueError, RecursionError):
        raise _Refused(-32700, "The body is not JSON.") from None
    if not (
        isinstance(message, dict)
        and message.get("jsonrpc") == "2.0"
        and isinstance(message.get("method"), str)
        and ("id" not in message or type(message["id"]) in (str, int))
    ):
        raise _Refused(-32600, "Send one JSON-RPC 2.0 message.")
    try:
        str(message.get("id")).encode()  # the answer repeats it, so it must be valid text
    except UnicodeEncodeError:
        raise _Refused(-32600, "The id is not valid text.") from None
    return message


def _decoded(value: str | None) -> str | None:
    if value is None or not (value.startswith("=?base64?") and value.endswith("?=")):
        return value
    try:
        return base64.b64decode(value[9:-2], validate=True).decode()
    except (binascii.Error, ValueError):
        return None


def _mismatch(header: str) -> _Refused:
    return _Refused(-32020, f"The {header} header is missing or disagrees with the body.")


def _version(request: Request, method: str, params: dict[str, Any]) -> str:
    """The request's protocol version, with its headers checked against its body."""
    version = request.headers.get("mcp-protocol-version")
    if version is None:
        raise _mismatch("MCP-Protocol-Version")
    if version not in _VERSIONS:
        raise _Refused(
            -32022,
            "Unsupported protocol version.",
            data={"supported": list(_VERSIONS), "requested": version},
        )
    meta = params.get("_meta")
    meta = meta if isinstance(meta, dict) else {}
    if version == _MODERN:
        if request.headers.get("mcp-method") != method:
            raise _mismatch("Mcp-Method")
        if method == "tools/call" and (
            (name := _decoded(request.headers.get("mcp-name"))) is None
            or name != params.get("name")
        ):
            raise _mismatch("Mcp-Name")
        if not {f"{_META}protocolVersion", f"{_META}clientCapabilities"} <= meta.keys():
            raise _Refused(-32602, "A required _meta key is missing.")
    if meta.get(f"{_META}protocolVersion", version) != version:
        raise _mismatch("MCP-Protocol-Version")
    return version


# -- one tool call ------------------------------------------------------------------------------


def _answer(
    tool: Tool, arguments: object, request: Request, connection: oauth.Connection
) -> Answer:
    """The tool inside a transaction PostgreSQL itself holds read-only (P4)."""
    args = tool.arguments.model_validate(arguments)
    with connection.transaction():
        connection.execute("SET TRANSACTION READ ONLY")
        return tool.run(args, request, connection)


def _audit(
    connection: oauth.Connection,
    access: AssistantAccess,
    tool: Tool,
    arguments: object,
    outcome: Outcome,
    reason: str,
) -> None:
    """One row per call, never the arguments' text or the result (P8)."""
    target_type, target_id = "assistant_connection", access.connection_id
    if tool.target_type is not None and isinstance(arguments, dict):
        try:
            target_id = UUID(str(arguments.get("id")))
            target_type = tool.target_type
        except ValueError:
            pass  # not an id: the row names the connection instead
    scope = Scope(access.org_id)
    audited = cast(AuditConnection, connection)
    with tenant_transaction(audited, scope):
        audit_event(
            audited,
            scope,
            actor=AuditActor(ActorKind.USER, access.identity_id),
            action="assistant.tool_called",
            target_type=target_type,
            target_id=target_id,
            outcome=outcome,
            reason=reason,
            after={"tool": tool.name, "client_host": urlsplit(access.client_id).hostname or ""},
        )


def _failed(tool: Tool, error: Exception) -> None:
    # The class name only: an exception's text can hold a query's values (P10).
    _logger.error("assistant.tool_failed tool=%s error=%s", tool.name, type(error).__name__)


def _call(
    tool: Tool,
    arguments: object,
    request: Request,
    connection: oauth.Connection,
    access: AssistantAccess,
) -> tuple[Answer | None, str]:
    """The answer, or the one plain sentence that stands in for it; audited either way."""
    answer, sentence, outcome = None, "", Outcome.SUCCESS
    request.state.session = _Person(access.identity_id, access.org_id)
    try:
        answer = _answer(tool, arguments, request, connection)
    except ValidationError as error:
        # Only the arguments' own models may blame the caller; an output model failing is ours.
        if error.title == tool.arguments.__name__:
            sentence, outcome = WRONG_ARGUMENT, Outcome.DENIED
        else:
            _failed(tool, error)
            sentence, outcome = FAILED, Outcome.ERROR
    except ProblemError as error:
        if error.code in (ErrorCode.NOT_FOUND, ErrorCode.FORBIDDEN):
            sentence, outcome = NOT_FOUND, Outcome.DENIED
        elif error.code in (ErrorCode.VALIDATION_FAILED, ErrorCode.BAD_REQUEST):
            sentence, outcome = WRONG_ARGUMENT, Outcome.DENIED
        else:
            _failed(tool, error)
            sentence, outcome = FAILED, Outcome.ERROR
    except Exception as error:
        _failed(tool, error)
        sentence, outcome = FAILED, Outcome.ERROR
    finally:
        del request.state.session
    try:
        _audit(connection, access, tool, arguments, outcome, _REASONS[sentence])
    except Exception as error:  # no row, no data (P8)
        _failed(tool, error)
        return None, FAILED
    return answer, sentence


def _tool_result(answer: Answer | None, sentence: str) -> dict[str, object]:
    if answer is None:
        return {"content": [{"type": "text", "text": sentence}], "isError": True}
    value = answer.model_dump(mode="json")
    text = json.dumps(value, ensure_ascii=False)
    return {"content": [{"type": "text", "text": text}], "structuredContent": value}


# -- the endpoint -------------------------------------------------------------------------------


@router.post("/api/v1/mcp", include_in_schema=False)
@public_route
async def mcp(
    request: Request,
    connection: oauth.Connection,
    access: Annotated[AssistantAccess, Depends(oauth.assistant_connection)],
) -> Response:
    refuse(ASSISTANT_CALLS, str(access.connection_id))
    refuse(ASSISTANT_DAILY, str(access.org_id))
    body = await _body(request)
    request_id = None
    try:
        message = _message(body)
        if "id" not in message:
            return Response(status_code=202)
        request_id, method = message["id"], message["method"]
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        result: dict[str, object]
        version = None
        if method == "initialize":
            asked = params.get("protocolVersion")
            if not isinstance(asked, str):
                raise _Refused(-32602, "initialize needs a protocolVersion.")
            result = {
                "protocolVersion": asked if asked in _OLDER else _OLDER[0],
                "capabilities": {"tools": {}},
                "serverInfo": _SERVER,
            }
        else:
            version = _version(request, method, params)
            if method == "ping":
                result = {}
            elif method == "server/discover":
                result = {
                    "supportedVersions": list(_VERSIONS),
                    "capabilities": {"tools": {}},
                    "serverInfo": _SERVER,
                }
            elif method == "tools/list":
                result = {"tools": [tool.describe() for tool in TOOLS.values()]}
            elif method == "tools/call":
                name = params.get("name")
                tool = TOOLS.get(name) if isinstance(name, str) else None
                if tool is None:
                    raise _Refused(-32602, "Unknown tool.", 200)
                arguments = params.get("arguments", {})
                answer, sentence = await asyncio.to_thread(
                    _call, tool, arguments, request, connection, access
                )
                if not isinstance(arguments, dict):
                    raise _Refused(-32602, "arguments must be an object.", 200)
                result = _tool_result(answer, sentence)
            else:
                raise _Refused(-32601, "Unknown method.", 404)
        if version == _MODERN:
            result["resultType"] = "complete"
            if method in ("server/discover", "tools/list"):
                result |= _CACHE
    except _Refused as refusal:
        return _error(request_id, refusal)
    return JSONResponse({"jsonrpc": "2.0", "id": request_id, "result": result})
