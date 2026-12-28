import { afterEach, describe, expect, it, vi } from "vitest";

import apiProxy, {
  cloudRunRequest,
  quotaRequest,
  type WorkerEnvironment,
} from "../worker/api-proxy";
import { jobsTickRequest } from "../../../infra/cron-worker/jobs-tick";

const environment: WorkerEnvironment = {
  CLOUD_RUN_ORIGIN: "https://flo-api-example-uc.a.run.app",
  ORIGIN_SHARED_SECRET: "test-origin-shared-secret-at-least-32-bytes",
};

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("Cloudflare API proxy", () => {
  it("strips /api from a health probe while preserving the request and query", async () => {
    const request = new Request(
      "https://xlr8flo.summello.com/api/healthz?probe=edge",
      {
        method: "POST",
        headers: { "X-Correlation-ID": "test-correlation" },
        body: "probe",
      },
    );

    const upstream = cloudRunRequest(request, environment);

    expect(upstream.url).toBe(
      "https://flo-api-example-uc.a.run.app/healthz?probe=edge",
    );
    expect(upstream.method).toBe("POST");
    expect(upstream.redirect).toBe("manual");
    expect(upstream.headers.get("x-correlation-id")).toBe("test-correlation");
    expect(upstream.headers.get("x-flo-origin-secret")).toBe(
      environment.ORIGIN_SHARED_SECRET,
    );
    await expect(upstream.text()).resolves.toBe("probe");
  });

  it("forwards /api/v1 routes with their prefix; only health probes lose /api", () => {
    // plant: strip /api from every path again -> the API answers 404 for every /api/v1 route
    expect(new URL(cloudRunRequest(new Request("https://xlr8flo.summello.com/api/v1/auth/sessions?x=1"), environment).url).pathname + "?x=1")
      .toBe("/api/v1/auth/sessions?x=1");
    expect(new URL(cloudRunRequest(new Request("https://xlr8flo.summello.com/api/v1/webhooks/email", { method: "POST", body: "{}" }), environment).url).pathname)
      .toBe("/api/v1/webhooks/email");
    expect(new URL(cloudRunRequest(new Request("https://xlr8flo.summello.com/api/readyz"), environment).url).pathname).toBe("/readyz");
    expect(new URL(cloudRunRequest(new Request("https://xlr8flo.summello.com/api/healthz"), environment).url).pathname).toBe("/healthz");
    expect(new URL(cloudRunRequest(new Request("https://xlr8flo.summello.com/api"), environment).url).pathname).toBe("/api");
  });

  it("makes the email webhook take part in CSRF and idempotency, and nothing else", async () => {
    const webhook = cloudRunRequest(
      new Request("https://xlr8flo.summello.com/api/v1/webhooks/email", {
        method: "POST",
        headers: {
          Cookie: "flo_session=browser-session; flo_csrf=forged",
          "svix-id": "msg_abc",
          "svix-timestamp": "1",
          "svix-signature": "v1,x",
        },
        body: "{}",
      }),
      environment,
    );
    const csrf = webhook.headers.get("x-csrf-token");
    expect(csrf).toBeTruthy();
    expect(webhook.headers.get("cookie")).toBe(`flo_csrf=${csrf}`);
    expect(webhook.headers.get("idempotency-key")).toBe("msg_abc");
    expect(webhook.headers.get("svix-signature")).toBe("v1,x");
    await expect(webhook.text()).resolves.toBe("{}");
    const keyed = cloudRunRequest(
      new Request("https://xlr8flo.summello.com/api/v1/webhooks/email", {
        method: "POST",
        headers: { "Idempotency-Key": "caller-chosen" },
        body: "{}",
      }),
      environment,
    );
    // plant: drop the delete -> the caller's key survives without svix-id
    expect(keyed.headers.get("idempotency-key")).toBeNull();
    // plant: drop the path or method check and these other requests get a synthesized pair
    for (const [method, path] of [["POST", "/api/v1/webhooks/other"], ["GET", "/api/v1/webhooks/email"]]) {
      const other = cloudRunRequest(
        new Request(`https://xlr8flo.summello.com${path}`, {
          method,
          headers: { Cookie: "flo_session=browser-session", "svix-id": "msg_abc" },
        }),
        environment,
      );
      expect(other.headers.get("x-csrf-token")).toBeNull();
      expect(other.headers.get("idempotency-key")).toBeNull();
      expect(other.headers.get("cookie")).toBe("flo_session=browser-session");
    }
  });

  it("forwards the two assistant discovery documents and no other well-known path", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response("{}"));
    vi.stubGlobal("fetch", fetchMock);
    const call = (path: string) => apiProxy.fetch(new Request(`https://xlr8flo.summello.com${path}`), environment);
    for (const path of ["/.well-known/oauth-authorization-server", "/.well-known/oauth-protected-resource/api/v1/mcp"]) {
      expect((await call(path)).status).toBe(200);
      expect(new URL((fetchMock.mock.lastCall![0] as Request).url).pathname).toBe(path);
    }
    for (const path of ["/.well-known/openid-configuration", "/.well-known/oauth-protected-resource", "/.well-known/oauth-authorization-server/x"]) {
      expect((await call(path)).status).toBe(503);
    }
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("overwrites a caller-supplied origin secret", () => {
    const upstream = cloudRunRequest(
      new Request("https://xlr8flo.summello.com/api/healthz", {
        headers: { "X-FLO-Origin-Secret": "attacker-controlled" },
      }),
      environment,
    );

    expect(upstream.headers.get("x-flo-origin-secret")).toBe(
      environment.ORIGIN_SHARED_SECRET,
    );
  });

  it("returns the upstream response without adding CORS headers", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response(JSON.stringify({ status: "ok" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    vi.stubGlobal("fetch", fetchMock);

    const response = await apiProxy.fetch(
      new Request("https://xlr8flo.summello.com/api/healthz"),
      environment,
    );

    expect(response.status).toBe(200);
    expect(response.headers.has("access-control-allow-origin")).toBe(false);
    expect(fetchMock).toHaveBeenCalledOnce();
  });

  it.each([
    "https://xlr8flo.summello.com/",
    "https://xlr8flo.summello.com/apiary",
    "https://xlr8flo.summello.com/api/internal/jobs/tick",
  ])("fails closed outside the configured public API surface: %s", async (url) => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await apiProxy.fetch(new Request(url), environment);

    expect(response.status).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it.each([
    "http://flo-api-example-uc.a.run.app",
    "https://example.com",
    "https://flo-api-example-uc.a.run.app/unexpected-path",
  ])("fails closed for an invalid Cloud Run origin: %s", async (origin) => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await apiProxy.fetch(
      new Request("https://xlr8flo.summello.com/api/healthz"),
      { ...environment, CLOUD_RUN_ORIGIN: origin },
    );

    expect(response.status).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("fails closed when the Worker secret binding is absent", async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);

    const response = await apiProxy.fetch(
      new Request("https://xlr8flo.summello.com/api/healthz"),
      { ...environment, ORIGIN_SHARED_SECRET: "" },
    );

    expect(response.status).toBe(503);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("authenticates the scheduled quota and job tick calls", async () => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    let scheduled: Promise<unknown> | undefined;

    apiProxy.scheduled({ scheduledTime: Date.UTC(2026, 9, 2, 12) }, environment, {
      waitUntil(promise) {
        scheduled = promise;
      },
    });
    await scheduled;

    expect(fetchMock).toHaveBeenCalledTimes(2);
    const quota = fetchMock.mock.calls[0]?.[0] as Request;
    const jobs = fetchMock.mock.calls[1]?.[0] as Request;
    expect(quota.url).toBe(
      "https://flo-api-example-uc.a.run.app/internal/health/quota",
    );
    expect(quota.headers.get("x-flo-origin-secret")).toBe(
      environment.ORIGIN_SHARED_SECRET,
    );
    expect(jobs.url).toBe(
      "https://flo-api-example-uc.a.run.app/internal/jobs/tick",
    );
    expect(jobs.method).toBe("POST");
    expect(jobs.headers.get("x-flo-origin-secret")).toBe(
      environment.ORIGIN_SHARED_SECRET,
    );
    expect(quotaRequest(environment).headers.get("x-flo-origin-secret")).toBe(
      environment.ORIGIN_SHARED_SECRET,
    );
    expect(
      jobsTickRequest(new URL(environment.CLOUD_RUN_ORIGIN), environment).headers.get(
        "x-flo-origin-secret",
      ),
    ).toBe(environment.ORIGIN_SHARED_SECRET);
  });

  it("sends the CSRF pair and a fresh Idempotency-Key the API requires on every tick", () => {
    // apps/api/tests/test_internal.py pins the API side of this exact shape. Without it
    // the production API answers the cron with 403, then 400, and no job ever runs.
    const origin = new URL(environment.CLOUD_RUN_ORIGIN);
    const first = jobsTickRequest(origin, environment);
    const second = jobsTickRequest(origin, environment);
    const token = first.headers.get("x-csrf-token");

    expect(token).toBeTruthy();
    expect(first.headers.get("cookie")).toBe(`flo_csrf=${token}`);
    expect(first.headers.get("idempotency-key")).toBeTruthy();
    expect(second.headers.get("idempotency-key")).not.toBe(first.headers.get("idempotency-key"));
    expect(second.headers.get("x-csrf-token")).not.toBe(token);
  });

  it("still starts the job tick when the independent quota call fails", async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(new Response(null, { status: 503 }))
      .mockResolvedValueOnce(new Response(null, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    let scheduled: Promise<unknown> | undefined;

    apiProxy.scheduled({ scheduledTime: Date.UTC(2026, 9, 2, 12) }, environment, {
      waitUntil(promise) {
        scheduled = promise;
      },
    });

    await expect(scheduled).rejects.toThrow("quota health check failed");
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const jobs = fetchMock.mock.calls[1]?.[0] as Request;
    expect(jobs.url).toContain("/internal/jobs/tick");
  });
});

it.each([
  [16, 30, "/internal/jobs/fx-ingest"],
  [18, 30, "/internal/jobs/fx-ingest"],
  [1, 30, "/internal/jobs/notification-digest"],
  [1, 0, null],
  [2, 30, "/internal/jobs/budget-reconcile"],
  [3, 30, "/internal/jobs/requisition-expiry"],
  [4, 30, "/internal/jobs/vendor-document-expiry"],
  [5, 30, "/internal/jobs/email-domain-check"],
  [5, 0, null],
  [6, 30, "/internal/jobs/business-monitors"],
  [6, 15, null],
  [7, 30, "/internal/jobs/approval-reminders"],
  [8, 30, "/internal/jobs/trials"],
  [4, 0, null],
  [3, 0, null],
  [3, 31, null],
  [7, 0, null],
  [12, 0, null],
  [16, 31, null],
])("schedules UTC %i:%i internal work", async (hour, minute, path) => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 200 }));
  vi.stubGlobal("fetch", fetchMock);
  let work: Promise<unknown> | undefined;
  apiProxy.scheduled({ scheduledTime: Date.UTC(2026, 9, 2, hour, minute) }, environment, {
    waitUntil(promise) { work = promise; },
  });
  await work;
  expect(fetchMock).toHaveBeenCalledTimes(path ? 3 : 2);
  const requests = fetchMock.mock.calls.map(call => call[0] as Request);
  expect(requests[0]?.url).toContain("/internal/health/quota");
  expect(requests[1]?.url).toContain("/internal/jobs/tick");
  for (const request of requests.slice(1)) {
    expect(request.headers.get("x-flo-origin-secret")).toBe(environment.ORIGIN_SHARED_SECRET);
    expect(request.headers.get("idempotency-key")).toBeTruthy();
    const csrf = request.headers.get("x-csrf-token");
    expect(csrf).toBeTruthy();
    expect(request.headers.get("cookie")).toBe(`flo_csrf=${csrf}`);
    expect(request.method).toBe("POST");
  }
  if (path) expect(requests[2]?.url).toContain(path);
});

it.each([[12, 0], [12, 1], [12, 29], [12, 45], [23, 59]])(
  "runs the job tick, which closes RFQs past their deadline, at UTC %i:%i",
  async (hour, minute) => {
    const fetchMock = vi.fn().mockResolvedValue(new Response(null, { status: 200 }));
    vi.stubGlobal("fetch", fetchMock);
    let work: Promise<unknown> | undefined;
    apiProxy.scheduled({ scheduledTime: Date.UTC(2026, 9, 2, hour, minute) }, environment, {
      waitUntil(promise) { work = promise; },
    });
    await work;
    const urls = fetchMock.mock.calls.map(call => (call[0] as Request).url);
    expect(urls.some(url => url.endsWith("/internal/jobs/tick"))).toBe(true);
  },
);

it("a failed FX call leaves the independent tick and quota running", async () => {
  const fetchMock = vi.fn().mockImplementation((request: Request) =>
    Promise.resolve(new Response(null, {
      status: request.url.endsWith("fx-ingest") ? 503 : 200,
    })),
  );
  vi.stubGlobal("fetch", fetchMock);
  let work: Promise<unknown> | undefined;
  apiProxy.scheduled({ scheduledTime: Date.UTC(2026, 9, 2, 16, 30) }, environment, {
    waitUntil(promise) { work = promise; },
  });
  await expect(work).rejects.toThrow("internal job failed with HTTP 503");
  expect(fetchMock).toHaveBeenCalledTimes(3);
});

it("tick delegates to the shared internal request contract (legacy shape plant)", async () => {
  const source = await import("node:fs/promises").then(fs => fs.readFile(
    new URL("../../../infra/cron-worker/jobs-tick.ts", import.meta.url), "utf8",
  ));
  const delegates = (text: string) => /return internalJobRequest\("\/internal\/jobs\/tick", origin, environment\)/.test(text);
  expect(delegates(source)).toBe(true);
  // The former inline implementation may carry the same headers today, but must not
  // diverge from the shared helper when its protocol changes.
  expect(delegates(source.replace('return internalJobRequest("/internal/jobs/tick", origin, environment)',
    'return new Request(new URL("/internal/jobs/tick", origin), { method: "POST" })'))).toBe(false);
});

it("replaces untrusted client IP with the Cloudflare visitor address", () => {
  const upstream = cloudRunRequest(new Request("https://example.test/api/healthz", {
    headers: { "X-FLO-Client-IP": "spoof", "CF-Connecting-IP": "203.0.113.8" },
  }), environment);
  expect(upstream.headers.get("X-FLO-Client-IP")).toBe("203.0.113.8");
  const absent = cloudRunRequest(new Request("https://example.test/api/healthz", {
    headers: { "X-FLO-Client-IP": "spoof" },
  }), environment);
  expect(absent.headers.has("X-FLO-Client-IP")).toBe(false);
});

it("forwards invitation tokens in headers without placing them in the URL", () => {
  const upstream = cloudRunRequest(new Request("https://example.test/api/v1/invitations/by-token", {
    headers: { "X-Invitation-Token": "disposable-test-token" },
  }), environment);
  expect(upstream.headers.get("X-Invitation-Token")).toBe("disposable-test-token");
  expect(upstream.url).not.toContain("disposable-test-token");
});
