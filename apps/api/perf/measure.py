"""Drive the real app with 40 concurrent sessions against a seeded LOCAL database (PERF-001/2/3).

    python -m perf.measure [--requests 2000] [--warmup 100] [--think 1.0] [--cold-runs 5]

Needs the environment `perf.seed` ran with (DATABASE_URL, MFA_ENCRYPTION_KEY). One uvicorn worker is
started by this script; the figures are server time as the local client sees it, so a laptop is not
the 1 GiB Cloud Run + Neon free tier (docs/ops/performance-baseline.md says so).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import platform
import random
import secrets
import socket
import statistics
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Any
from uuid import uuid4

import httpx
import psycopg
import pyotp

from flo.kernel.config import Settings
from flo.kernel.tenancy.context import Scope
from flo.modules.reporting.summaries import refresh_org, summary_status
from perf.seed import PASSWORD, USERS, RefusedHost, refuse_reason, totp_secret, user_email
from tests.restricted_login import ROLE, hand_over

USER_COUNT = USERS
SAFE = frozenset({"GET", "HEAD"})
SECRET_HEADER = "X-FLO-Origin-Secret"
# p95 budgets in seconds: PERF-001 / PERF-002 / PERF-003
BUDGETS = {"ordinary": 0.5, "grid": 2.0, "dashboard": 3.0}


class MeasureError(Exception):
    """The run cannot produce a trustworthy figure (the server would not start, a call failed)."""


# --- statistics and verdicts ------------------------------------------------------------------


def percentile(samples: Sequence[float], q: float) -> float:
    """Nearest-rank percentile: the smallest sample with at least q of the samples at or below."""
    if not samples:
        raise ValueError("no samples")
    ordered = sorted(samples)
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def verdict(group: str, p95: float) -> str:
    """PASS when p95 is at or under the group's budget: exactly at budget passes."""
    return "PASS" if p95 <= BUDGETS[group] else "FAIL"


def summarize(
    results: dict[tuple[str, str], list[float]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Per-endpoint rows and per-group rows (with verdict) from {(group, endpoint): seconds}."""
    endpoints = [_row(group, name, seconds) for (group, name), seconds in sorted(results.items())]
    groups: dict[str, dict[str, Any]] = {}
    for group in BUDGETS:
        pooled = [s for (g, _), seconds in results.items() if g == group for s in seconds]
        if pooled:
            p95 = percentile(pooled, 0.95)
            groups[group] = {
                "n": len(pooled),
                "p50": percentile(pooled, 0.5),
                "p95": p95,
                "max": max(pooled),
                "budget": BUDGETS[group],
                "verdict": verdict(group, p95),
            }
    return endpoints, groups


def _row(group: str, endpoint: str, seconds: list[float]) -> dict[str, Any]:
    return {
        "group": group,
        "endpoint": endpoint,
        "n": len(seconds),
        "p50": percentile(seconds, 0.5),
        "p95": percentile(seconds, 0.95),
        "max": max(seconds),
    }


def exit_code(errors: int) -> int:
    """Non-zero when any request errored (figures from a broken run are not figures). A group
    over budget is a reported FAIL, not a failed run."""
    return 1 if errors else 0


# --- the server -------------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def server_env(origin_secret: str, port: int) -> dict[str, str]:
    env = dict(os.environ)
    env.update(PORT=str(port), ORIGIN_SHARED_SECRET=origin_secret)
    env.setdefault("EMAIL_PROVIDER", "smtp")
    env.setdefault("STORAGE_PROVIDER", "local")
    # Row-level security applies to the timed API, as in production (see `restrict`).
    env["PGOPTIONS"] = f"-c role={ROLE}"
    return env


def restrict(database_url: str) -> None:
    """Give the seeded tables to the restricted role the server runs as. Setup keeps the login it
    seeded with. Local databases only: this creates a role and changes every table's owner."""
    # the role itself is created through TEST_DATABASE_URL when that is set
    for url in (database_url, os.environ.get("TEST_DATABASE_URL") or database_url):
        if reason := refuse_reason(url):
            raise RefusedHost(reason)
    hand_over(database_url)


def start_server(origin_secret: str) -> tuple[subprocess.Popen[bytes], int, float]:
    """Spawn the app, return (process, port, seconds from spawn to its first 200 on /healthz)."""
    port = free_port()
    started = time.perf_counter()
    log = tempfile.TemporaryFile()
    process = subprocess.Popen(
        [sys.executable, "-m", "flo.api.health"],
        env=server_env(origin_secret, port),
        stdout=log,
        stderr=log,
    )
    deadline = started + 120
    while time.perf_counter() < deadline:
        if process.poll() is not None:
            log.seek(0)
            tail = log.read().decode(errors="replace")[-1500:]
            raise MeasureError(f"the API process exited before it became healthy: {tail}")
        try:
            reply = httpx.get(
                f"http://127.0.0.1:{port}/healthz",
                headers={SECRET_HEADER: origin_secret},
                timeout=1,
            )
            if reply.status_code == 200:
                return process, port, time.perf_counter() - started
        except httpx.HTTPError:
            pass  # not up yet: keep polling
        time.sleep(0.02)
    process.kill()
    raise MeasureError("the API did not become healthy within 120 s")


def stop_server(process: subprocess.Popen[bytes]) -> None:
    process.terminate()
    try:
        process.wait(timeout=30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


@contextmanager
def running_server(origin_secret: str) -> Iterator[tuple[int, float]]:
    process, port, first_200 = start_server(origin_secret)
    try:
        yield port, first_200
    finally:
        stop_server(process)


def cold_starts(origin_secret: str, runs: int) -> list[float]:
    """Process start to first 200 on /healthz, `runs` times (OPS-006, apart from PERF-001)."""
    out: list[float] = []
    for _ in range(runs):
        with running_server(origin_secret) as (_, seconds):
            out.append(seconds)
    return out


# --- a signed-in session ------------------------------------------------------------------------


class Session:
    """One user. The session and CSRF cookies are Secure, which a cookie jar will not send over
    http://127.0.0.1, so the Cookie header is set by hand."""

    def __init__(self, client: httpx.AsyncClient, number: int) -> None:
        self.client = client
        self.number = number
        self.cookies: dict[str, str] = {}

    async def request(
        self, method: str, path: str, *, ok: tuple[int, ...] = (200, 201, 202, 204), **kwargs: Any
    ) -> httpx.Response:
        headers = dict(kwargs.pop("headers", {}))
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if method not in SAFE:
            headers["X-CSRF-Token"] = self.cookies.get("flo_csrf", "")
            headers.setdefault("Idempotency-Key", str(uuid4()))
        reply = await self.client.request(method, path, headers=headers, **kwargs)
        for header in reply.headers.get_list("set-cookie"):
            jar: SimpleCookie = SimpleCookie()
            jar.load(header)
            for name, morsel in jar.items():
                if morsel.value:
                    self.cookies[name] = morsel.value
                else:
                    self.cookies.pop(name, None)
        if reply.status_code not in ok:
            raise MeasureError(f"{method} {path}: {reply.status_code} {reply.text[:300]}")
        return reply

    async def sign_in(self) -> None:
        await self.request("GET", "/api/v1/auth/csrf")
        await self.request(
            "POST",
            "/api/v1/auth/login",
            json={"email": user_email(self.number), "password": PASSWORD},
        )
        totp = pyotp.TOTP(totp_secret(self.number))
        try:
            await self.request("POST", "/api/v1/auth/mfa/verify", json={"code": totp.now()})
        except MeasureError:
            # A code is accepted once: a re-run inside the same 30 s step waits for the next one.
            await asyncio.sleep(totp.interval - time.time() % totp.interval + 0.5)
            await self.request("POST", "/api/v1/auth/mfa/verify", json={"code": totp.now()})


@asynccontextmanager
async def sessions(port: int, origin_secret: str, count: int) -> AsyncIterator[list[Session]]:
    limits = httpx.Limits(max_connections=count + 8)
    async with httpx.AsyncClient(
        base_url=f"http://127.0.0.1:{port}",
        headers={SECRET_HEADER: origin_secret},
        timeout=60,
        limits=limits,
    ) as client:
        users = [Session(client, n) for n in range(1, count + 1)]
        # Sign in one by one: login throttling jitter and argon2 concurrency are not under test.
        for user in users:
            await user.sign_in()
        yield users


# --- the world the mix reads and writes ---------------------------------------------------------


@dataclass
class World:
    projects: list[str]
    requisitions: list[str]
    orders: list[str]
    vendors: list[str]
    kpis: list[str]
    dimensions: list[str]  # reportable tag groups, for the breakdown
    submits: list[tuple[str, str]]  # (requisition id, its If-Match version), each a fresh draft
    decisions: list[tuple[str, int]]  # (open approval task id, document version)


async def _page_ids(user: Session, path: str, count: int = 20) -> list[str]:
    rows = (await user.request("GET", path)).json()["rows"]
    return [row["id"] for row in rows[:count]]


async def _draft(user: Session, project_id: str, address: dict[str, str]) -> tuple[str, str]:
    """A submit-ready draft: header, delivery address and one line. Returns (id, version)."""
    created = await user.request(
        "POST", "/api/v1/requisitions", json={"title": "Perf draft", "project_id": project_id}
    )
    rid = created.json()["id"]
    patched = await user.request(
        "PATCH",
        f"/api/v1/requisitions/{rid}",
        headers={"If-Match": created.headers["etag"]},
        json={
            "justification": "Reference load baseline",
            "needed_by": "2099-01-01",
            "delivery_address_id": address[created.json()["bu_id"]],
        },
    )
    line = await user.request(
        "POST",
        f"/api/v1/requisitions/{rid}/lines",
        headers={"If-Match": patched.headers["etag"]},
        json={
            "line_type": "item",
            "description": "Seeded line",
            "quantity": "2",
            "uom_code": "EA",
            "unit_price": "100",
        },
    )
    return rid, line.headers["etag"]


async def prepare(users: list[Session], submits: int, decisions: int) -> World:
    """Reads the ids the mix needs and creates the drafts and open approval tasks it will consume.
    Untimed; everything goes through the API so the data is what the application would make."""
    owner, other = users[0], users[1]
    projects = await _page_ids(owner, "/api/v1/projects")
    unit = (await owner.request("GET", f"/api/v1/projects/{projects[0]}")).json()["bu_id"]
    lookup = await owner.request(
        "GET", "/api/v1/requisitions/lookups/delivery_address", params={"bu_id": unit}
    )
    address = {unit: lookup.json()["rows"][0]["value"]}
    world = World(
        projects=projects,
        requisitions=await _page_ids(owner, "/api/v1/requisitions"),
        orders=await _page_ids(owner, "/api/v1/purchase-orders"),
        vendors=await _page_ids(owner, "/api/v1/vendors"),
        kpis=[
            k["code"]
            for k in (
                await owner.request("GET", "/api/v1/reporting/kpis/?audience=operational")
            ).json()
        ],
        dimensions=[
            g["id"] for g in (await owner.request("GET", "/api/v1/reporting/dimensions")).json()
        ],
        submits=[],
        decisions=[],
    )
    for n in range(submits):
        world.submits.append(await _draft(owner, projects[n % len(projects)], address))
    for n in range(decisions):
        rid, version = await _draft(owner, projects[n % len(projects)], address)
        sent = await owner.request(
            "POST",
            f"/api/v1/requisitions/{rid}/transitions",
            headers={"If-Match": version},
            json={"to": "approval_pending"},
        )
        instance = (
            await other.request(
                "GET", f"/api/v1/approvals/instances/{sent.json()['approval']['instance_id']}"
            )
        ).json()
        world.decisions.append((instance["tasks"][-1]["id"], instance["document_version"]))
    return world


# --- the mix ------------------------------------------------------------------------------------

Call = Callable[[Session], Awaitable[httpx.Response]]


@dataclass(frozen=True)
class Item:
    group: str
    name: str
    call: Call
    actor: int | None = (
        None  # a write runs as one given user (the requester differs from the approver)
    )


def get(path: str, **params: str) -> Call:
    async def call(user: Session) -> httpx.Response:
        return await user.request("GET", path, params=params)

    return call


def mix(world: World, rng: random.Random) -> dict[str, list[Item]]:
    """Endpoints per category; every endpoint is requested at least once in a run."""
    pick = rng.choice
    detail = [
        Item("ordinary", "GET project", get(f"/api/v1/projects/{pick(world.projects)}")),
        Item(
            "ordinary", "GET requisition", get(f"/api/v1/requisitions/{pick(world.requisitions)}")
        ),
        Item(
            "ordinary", "GET purchase order", get(f"/api/v1/purchase-orders/{pick(world.orders)}")
        ),
        Item("ordinary", "GET vendor", get(f"/api/v1/vendors/{pick(world.vendors)}")),
        Item(
            "ordinary",
            "GET project balance",
            get(f"/api/v1/projects/{pick(world.projects)}/balance"),
        ),
    ]
    grids = [
        Item("grid", "GET projects", get("/api/v1/projects")),
        Item("grid", "GET requisitions", get("/api/v1/requisitions")),
        Item("grid", "GET purchase orders", get("/api/v1/purchase-orders")),
        Item("grid", "GET vendors", get("/api/v1/vendors")),
        Item("grid", "GET project ledger", get(f"/api/v1/projects/{pick(world.projects)}/ledger")),
        Item(
            "grid",
            "GET search",
            get("/api/v1/search", q=pick(["Capital", "Requisition", "Vendor", "PO0"])),
        ),
    ]
    dashboard = [
        Item(
            "dashboard",
            "GET kpi definitions",
            get("/api/v1/reporting/kpis/", audience="operational"),
        ),
        Item(
            "dashboard",
            "GET kpi value",
            get(f"/api/v1/reporting/kpis/{pick(world.kpis)}/values", period="life"),
        ),
        Item(
            "dashboard",
            "GET time series",
            get("/api/v1/reporting/time-series", grain="month", period="fiscal_year"),
        ),
        Item(
            "dashboard",
            "GET breakdown",
            get("/api/v1/reporting/breakdown", group_id=pick(world.dimensions)),
        ),
        Item("dashboard", "GET drill", get("/api/v1/reporting/drill", page_size="50")),
        Item("dashboard", "GET dimensions", get("/api/v1/reporting/dimensions")),
    ]
    return {"detail": detail, "grid": grids, "dashboard": dashboard}


def submit_item(rid: str, version: str) -> Item:
    async def call(user: Session) -> httpx.Response:
        return await user.request(
            "POST",
            f"/api/v1/requisitions/{rid}/transitions",
            headers={"If-Match": version},
            json={"to": "approval_pending"},
        )

    return Item("ordinary", "POST requisition submit", call, actor=0)


def decision_item(task: str, version: int) -> Item:
    async def call(user: Session) -> httpx.Response:
        return await user.request(
            "POST",
            f"/api/v1/approvals/tasks/{task}/decisions",
            json={"outcome": "approve", "document_version": version},
        )

    return Item("ordinary", "POST approval decision", call, actor=1)


def plan(world: World, requests: int, rng: random.Random) -> list[Item]:
    """60 % detail GETs, 25 % grids and search, 10 % dashboard, 5 % writes (half submit, half
    approve, each on its own pre-made item), shuffled."""
    items: list[Item] = []
    for category, share in (("detail", 0.60), ("grid", 0.25), ("dashboard", 0.10)):
        # Fresh draws per request (ids and queries vary); the endpoint cycles so none is skipped.
        count = max(len(mix(world, rng)[category]), round(requests * share))
        for n in range(count):
            endpoints = mix(world, rng)[category]
            items.append(endpoints[n % len(endpoints)])
    items += [submit_item(*pair) for pair in world.submits]
    items += [decision_item(*pair) for pair in world.decisions]
    rng.shuffle(items)
    return items


# --- running it ---------------------------------------------------------------------------------


@dataclass
class Outcome:
    results: dict[tuple[str, str], list[float]] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)
    count: int = 0


async def drive(users: list[Session], items: list[Item], think: float, outcome: Outcome) -> float:
    """40 workers, one per session, pull from one queue with `think` seconds between requests.
    Returns wall seconds. Errors always land in `outcome`; the warm-up passes a throwaway one."""
    queue: asyncio.Queue[Item] = asyncio.Queue()
    for item in items:
        queue.put_nowait(item)

    async def worker(own: Session) -> None:
        while True:
            try:
                item = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            user = users[item.actor] if item.actor is not None else own
            started = time.perf_counter()
            try:
                await item.call(user)
            except (MeasureError, httpx.HTTPError) as exc:
                outcome.errors.append(f"{item.name}: {str(exc)[:200]}")
            else:
                outcome.results.setdefault((item.group, item.name), []).append(
                    time.perf_counter() - started
                )
            outcome.count += 1
            await asyncio.sleep(think)

    started = time.perf_counter()
    await asyncio.gather(*(worker(user) for user in users))
    return time.perf_counter() - started


def storage_reachable(settings: Settings) -> bool:
    """The import and the export both read and write the object store (`flo up`)."""
    if settings.storage_endpoint_url is None:
        return False
    host_port = settings.storage_endpoint_url.get_secret_value().split("//")[-1].split("/")[0]
    host, _, port = host_port.partition(":")
    try:
        socket.create_connection((host, int(port or 80)), timeout=2).close()
    except OSError:
        return False
    return True


async def _tick(user: Session) -> None:
    # An atomic commit is one job with no deadline, run inside this request: at 10,000 rows it
    # takes about an hour, so no read timeout here.
    await user.request("POST", "/internal/jobs/tick", timeout=None)


async def _until(
    user: Session, path: str, done: tuple[str, ...], fail: tuple[str, ...]
) -> dict[str, Any]:
    # A 10,000-row import measured 94 minutes on a laptop: allow 2 hours per stage.
    deadline = time.perf_counter() + 7200
    while time.perf_counter() < deadline:
        # A job runs inside its tick request, so a poll can wait behind one: no 60 s cap.
        body = (await user.request("GET", path, timeout=None)).json()
        if body["status"] in done:
            return dict(body)
        if body["status"] in fail:
            raise MeasureError(f"{path} ended {body['status']}")
        await _tick(user)
        await asyncio.sleep(0.5)
    raise MeasureError(f"{path} did not finish in 2 hours")


async def timed_import(user: Session, rows: int) -> float:
    """Seconds from upload to `committed` for a CSV of `rows` rows of the `projects` template."""
    template = (await user.request("GET", "/api/v1/imports/templates/projects/file")).text
    header = template.splitlines()[1].split(",")
    values = {
        "bu_code": "PERF-OPS",
        "department_code": "OPS",
        "ledger_account_code": "6100",
        "currency": "USD",
    }
    lines = [",".join(header)]
    for n in range(rows):
        row = {"external_ref": f"IMPORT-{n}", "name": f"Imported project {n}", **values}
        lines.append(",".join(row.get(column, "") for column in header))
    started = time.perf_counter()
    batch = (
        await user.request(
            "POST",
            "/api/v1/imports",
            data={"template": "projects"},
            files={"file": ("projects.csv", "\n".join(lines).encode(), "text/csv")},
        )
    ).json()
    path = f"/api/v1/imports/{batch['id']}"
    await user.request("PUT", f"{path}/mapping", json={"mapping": {h: h for h in header}})
    await user.request("POST", f"{path}/validate")
    await _until(user, path, ("validated",), ("failed", "failed_validation", "cancelled"))
    await user.request("POST", f"{path}/commit", json={"mode": "atomic"})
    await _until(user, path, ("committed",), ("failed", "cancelled"))
    return time.perf_counter() - started


async def timed_export(user: Session) -> float:
    """Seconds from requesting the organization-level project report (xlsx) to `done`."""
    started = time.perf_counter()
    export = (
        await user.request(
            "POST", "/api/v1/reporting/exports", json={"format": "xlsx", "period": "fiscal_year"}
        )
    ).json()
    await _until(
        user,
        f"/api/v1/reporting/exports/{export['id']}",
        ("done",),
        ("failed", "cancelled", "expired"),
    )
    return time.perf_counter() - started


def refresh_summaries(settings: Settings) -> None:
    """Bring the large organization's reporting summaries current and prove it (untimed)."""
    assert settings.database_url is not None
    with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as conn:
        row = conn.execute(
            "SELECT org_id FROM project GROUP BY org_id ORDER BY count(*) DESC LIMIT 1"
        ).fetchone()
        assert row is not None
        scope = Scope(row[0])
        refresh_org(conn, scope)
        status = summary_status(conn, scope).status
        if status != "current":
            raise MeasureError(f"reporting summaries are {status}, not current, before the run")


async def run(args: argparse.Namespace, settings: Settings, origin_secret: str) -> dict[str, Any]:
    rng = random.Random(20261215)
    writes = max(2, round(args.requests * 0.05))
    submits, decisions = (writes + 1) // 2, writes // 2
    assert settings.database_url is not None
    restrict(settings.database_url.get_secret_value())
    with running_server(origin_secret) as (port, first_200):
        async with sessions(port, origin_secret, args.users) as users:
            world = await prepare(users, submits, decisions)
            # prepare() wrote reservations, which marks the summaries stale; the dashboard is
            # measured on current ones. The measured writes make them stale again during the run.
            refresh_summaries(settings)
            warm = [rng.choice(sum(mix(world, rng).values(), [])) for _ in range(args.warmup)]
            warmed = Outcome()
            await drive(users, warm, args.think, warmed)  # timings dropped, errors kept
            outcome = Outcome(errors=[f"warm-up: {e}" for e in warmed.errors])
            items = plan(world, args.requests, rng)
            wall = await drive(users, items, args.think, outcome)
            timed: dict[str, Any] = {}
            if args.skip_jobs:
                timed["skipped"] = "--skip-jobs"
            elif not storage_reachable(settings):
                timed["skipped"] = "object store not reachable (flo up); not measured"
            else:
                for name, job in (
                    ("import", lambda: timed_import(users[0], args.import_rows)),
                    ("export", lambda: timed_export(users[0])),
                ):
                    try:
                        timed[name] = await job()
                    except (MeasureError, httpx.HTTPError) as exc:
                        timed[name] = f"failed: {exc or type(exc).__name__}"
                        outcome.errors.append(f"{name} job: {exc or type(exc).__name__}")
    endpoints, groups = summarize(outcome.results)
    return {
        "requests": outcome.count,
        "wall_seconds": wall,
        "errors": outcome.errors,
        "endpoints": endpoints,
        "groups": groups,
        "jobs": timed,
        "first_200_of_this_run": first_200,
    }


def report(result: dict[str, Any], cold: list[float]) -> str:
    """Markdown the baseline document is built from."""
    out = [
        f"requests {result['requests']} in {result['wall_seconds']:.0f} s, "
        f"errors {len(result['errors'])}",
        "",
    ]
    out += ["| group | n | p50 | p95 | max | budget | verdict |", "|---|---|---|---|---|---|---|"]
    for name, g in result["groups"].items():
        out.append(
            f"| {name} | {g['n']} | {g['p50'] * 1000:.0f} ms | {g['p95'] * 1000:.0f} ms | "
            f"{g['max'] * 1000:.0f} ms | {g['budget'] * 1000:.0f} ms | {g['verdict']} |"
        )
    out += ["", "| endpoint | group | n | p50 | p95 | max |", "|---|---|---|---|---|---|"]
    for e in result["endpoints"]:
        out.append(
            f"| {e['endpoint']} | {e['group']} | {e['n']} | {e['p50'] * 1000:.0f} ms | "
            f"{e['p95'] * 1000:.0f} ms | {e['max'] * 1000:.0f} ms |"
        )
    out += ["", f"jobs (excluded from the percentiles): {json.dumps(result['jobs'])}"]
    if cold:
        out += [
            "",
            f"cold start (process start to first 200 on /healthz), {len(cold)} runs: "
            f"median {statistics.median(cold):.2f} s, max {max(cold):.2f} s",
        ]
    out += [f"error: {e}" for e in result["errors"][:10]]
    return "\n".join(out)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=2000)
    parser.add_argument("--warmup", type=int, default=100)
    parser.add_argument(
        "--think", type=float, default=1.0, help="seconds between a user's requests"
    )
    parser.add_argument("--users", type=int, default=USER_COUNT, help="concurrent sessions")
    parser.add_argument("--cold-runs", type=int, default=5)
    parser.add_argument("--import-rows", type=int, default=10_000)
    parser.add_argument("--skip-jobs", action="store_true", help="skip the import and the export")
    parser.add_argument("--json", help="also write the raw result here")
    args = parser.parse_args(argv)
    if reason := refuse_reason(os.environ.get("DATABASE_URL")):
        print(reason, file=sys.stderr)
        return 2
    settings = Settings()
    origin_secret = secrets.token_urlsafe(32)
    result = asyncio.run(run(args, settings, origin_secret))
    cold = cold_starts(origin_secret, args.cold_runs) if args.cold_runs else []
    print(report(result, cold))
    print(
        f"\nhost: {platform.platform()} / {platform.machine()}, python {platform.python_version()}"
    )
    with psycopg.connect(
        settings.database_url.get_secret_value() if settings.database_url else ""
    ) as conn:
        print(f"postgres: {conn.execute('SHOW server_version').fetchone()[0]}")  # type: ignore[index]
    if args.json:
        with open(args.json, "w") as handle:
            json.dump(result | {"cold_starts": cold}, handle, indent=2)
    return exit_code(len(result["errors"]))


if __name__ == "__main__":
    sys.exit(main())
