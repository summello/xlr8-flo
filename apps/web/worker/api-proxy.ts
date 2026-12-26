import { internalJobRequest, tickJobs } from "../../../infra/cron-worker/jobs-tick";

const API_PREFIX = "/api";
const ORIGIN_SECRET_HEADER = "X-FLO-Origin-Secret";
const EMAIL_WEBHOOK_PATH = "/api/v1/webhooks/email";
const HEALTH_PATHS = new Set(["/healthz", "/readyz"]);
// E30-S14: the two OAuth discovery documents, the only paths outside /api that reach the API.
const DISCOVERY_PATHS = new Set([
  "/.well-known/oauth-authorization-server",
  "/.well-known/oauth-protected-resource/api/v1/mcp",
]);

export interface WorkerEnvironment {
  CLOUD_RUN_ORIGIN: string;
  ORIGIN_SHARED_SECRET: string;
}

interface WorkerExecutionContext {
  waitUntil(promise: Promise<unknown>): void;
}

function originSharedSecret(environment: WorkerEnvironment): string {
  if (environment.ORIGIN_SHARED_SECRET.length < 32) {
    throw new TypeError("ORIGIN_SHARED_SECRET must be configured");
  }
  return environment.ORIGIN_SHARED_SECRET;
}

function parseCloudRunOrigin(value: string): URL {
  const origin = new URL(value);
  const isOriginOnly =
    origin.pathname === "/" && origin.search === "" && origin.hash === "";
  if (
    origin.protocol !== "https:" ||
    !origin.hostname.endsWith(".run.app") ||
    origin.username !== "" ||
    origin.password !== "" ||
    !isOriginOnly
  ) {
    throw new TypeError("CLOUD_RUN_ORIGIN must be an HTTPS Cloud Run origin");
  }
  return origin;
}

export function cloudRunRequest(request: Request, environment: WorkerEnvironment): Request {
  const incoming = new URL(request.url);
  const discovery = DISCOVERY_PATHS.has(incoming.pathname);
  if (!discovery && incoming.pathname !== API_PREFIX && !incoming.pathname.startsWith(`${API_PREFIX}/`)) {
    throw new TypeError("request is outside the API route");
  }

  const origin = parseCloudRunOrigin(environment.CLOUD_RUN_ORIGIN);
  const isEmailWebhook = request.method === "POST" && incoming.pathname === EMAIL_WEBHOOK_PATH;
  incoming.protocol = origin.protocol;
  incoming.host = origin.host;
  // The API's routes live under /api/v1 (the dev proxy forwards /api unchanged); only the
  // health probes sit at the root of the Cloud Run service, so only they lose the prefix.
  // Stripping every path sent /api/v1/... to /v1/... and 404'd the whole app in production.
  const unprefixed = discovery ? incoming.pathname : incoming.pathname.slice(API_PREFIX.length) || "/";
  incoming.pathname = HEALTH_PATHS.has(unprefixed) ? unprefixed : incoming.pathname;
  if (
    unprefixed === "/internal" ||
    unprefixed.startsWith("/internal/") ||
    incoming.pathname === "/internal" ||
    incoming.pathname.startsWith("/internal/")
  ) {
    throw new TypeError("internal routes are unavailable through the public proxy");
  }
  const upstream = new Request(new Request(incoming, request), { redirect: "manual" });
  upstream.headers.delete("X-FLO-Client-IP");
  const visitor = request.headers.get("CF-Connecting-IP");
  if (visitor) upstream.headers.set("X-FLO-Client-IP", visitor);
  upstream.headers.set(ORIGIN_SECRET_HEADER, originSharedSecret(environment));
  if (isEmailWebhook) {
    // Resend is not a browser: it takes part in the CSRF and idempotency protocol through this
    // proxy (as the cron does) instead of the API exempting the route. The whole Cookie header
    // is replaced, so no browser session cookie can ride along. The Svix headers and the body
    // pass through unchanged; the delivery's own svix-id is the idempotency key.
    const csrf = crypto.randomUUID();
    upstream.headers.set("Cookie", `flo_csrf=${csrf}`);
    upstream.headers.set("X-CSRF-Token", csrf);
    // a caller-supplied key must never survive: without svix-id the API answers 400
    upstream.headers.delete("Idempotency-Key");
    const svixId = request.headers.get("svix-id");
    if (svixId) upstream.headers.set("Idempotency-Key", svixId);
  }
  return upstream;
}

export function quotaRequest(environment: WorkerEnvironment): Request {
  const origin = parseCloudRunOrigin(environment.CLOUD_RUN_ORIGIN);
  return new Request(new URL("/internal/health/quota", origin), {
    headers: { [ORIGIN_SECRET_HEADER]: originSharedSecret(environment) },
    redirect: "manual",
  });
}

async function checkQuota(environment: WorkerEnvironment): Promise<void> {
  const response = await fetch(quotaRequest(environment));
  if (!response.ok) {
    throw new Error(`quota health check failed with HTTP ${response.status}`);
  }
}

async function runScheduledWork(environment: WorkerEnvironment, scheduledTime: number): Promise<void> {
  const origin = parseCloudRunOrigin(environment.CLOUD_RUN_ORIGIN);
  const time = new Date(scheduledTime);
  const work = [checkQuota(environment), tickJobs(origin, environment)];
  const hour = time.getUTCHours();
  if (time.getUTCMinutes() === 30) {
    const path = hour === 16 || hour === 18 ? "/internal/jobs/fx-ingest"
      : hour === 1 ? "/internal/jobs/notification-digest"
      : hour === 2 ? "/internal/jobs/budget-reconcile"
      : hour === 3 ? "/internal/jobs/requisition-expiry"
      : hour === 4 ? "/internal/jobs/vendor-document-expiry"
      : hour === 5 ? "/internal/jobs/email-domain-check"
      : hour === 6 ? "/internal/jobs/business-monitors"
      : hour === 7 ? "/internal/jobs/approval-reminders"
      : hour === 8 ? "/internal/jobs/trials" : null;
    if (path) {
      work.push(fetch(internalJobRequest(path, origin, environment)).then(response => {
        if (!response.ok) throw new Error(`internal job failed with HTTP ${response.status}`);
      }));
    }
  }
  const results = await Promise.allSettled(work);
  const failure = results.find(result => result.status === "rejected");
  if (failure?.status === "rejected") throw failure.reason;
}

export default {
  async fetch(request: Request, environment: WorkerEnvironment): Promise<Response> {
    try {
      return await fetch(cloudRunRequest(request, environment));
    } catch (error) {
      if (error instanceof TypeError) {
        return new Response("Service unavailable", { status: 503 });
      }
      throw error;
    }
  },
  scheduled(
    controller: { scheduledTime: number },
    environment: WorkerEnvironment,
    context: WorkerExecutionContext,
  ): void {
    context.waitUntil(runScheduledWork(environment, controller.scheduledTime));
  },
};
