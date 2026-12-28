import type { Page, Route } from "@playwright/test";

export const QUERY = "?client_id=https%3A%2F%2Fassistant.example%2Fclient.json&state=xyz&code_challenge=abc";
export const CALLBACK = "https://assistant.example/callback";

export const preview = (over: Record<string, unknown> = {}) => ({
  client_name: "Example Assistant", client_host: "assistant.example", organization_id: "00000000-0000-4000-8000-0000000000a1", organization_name: "Acme",
  redirect_host: "assistant.example", loopback: false, cancel_to: `${CALLBACK}?error=access_denied&state=xyz`, ...over,
});

export const connection = (over: Record<string, unknown> = {}) => ({
  id: "00000000-0000-4000-8000-000000000001", client_name: "Example Assistant", client_host: "assistant.example",
  created_at: "2026-12-20T10:00:00Z", last_used_at: null, person: "Ada", ...over,
});

type Answer = { status?: number; body?: unknown; headers?: Record<string, string> };
export type Options = {
  request?: Answer; consent?: Answer; logout?: Answer; own?: Answer; organization?: Answer; put?: Answer; organizations?: number;
};

const fulfil = (route: Route, { status = 200, body = {}, headers = {} }: Answer) =>
  route.fulfill({ status, contentType: "application/json", headers, body: JSON.stringify(body) });

export const refusal = (checks: Record<string, unknown>, status = 422): Answer =>
  ({ status, body: { status, title: "Refused", type: "about:blank", correlation_id: "fixture", checks } });
export const stepUp: Answer = { status: 403, headers: { "WWW-Authenticate": "step-up" }, body: { title: "Sign in again" } };

/** page.route answers for the three screens; also catches the redirect back to the assistant. */
export async function stubAssistants(page: Page, options: Options = {}) {
  const calls: string[] = [];
  let rows = [connection()];
  let enabled = true;
  await page.route("**/api/v1/**", route => fulfil(route, { status: 404 }));
  await page.route(`${CALLBACK}**`, route => route.fulfill({ contentType: "text/html", body: "<h1>Back at the assistant</h1>" }));
  await page.route("**/api/v1/auth/sessions", route => fulfil(route, { body: [] }));
  await page.route("**/api/v1/auth/csrf", route => fulfil(route, {}));
  await page.route("**/api/v1/auth/google", route => fulfil(route, { body: { enabled: false } }));
  await page.route("**/api/v1/auth/organizations", route => fulfil(route, { body: { items: Array.from({ length: options.organizations ?? 1 }, (_, i) => ({ id: `${i}`, name: `Org ${i}` })), current_org_id: "0" } }));
  await page.route("**/api/v1/auth/logout", route => fulfil(route, options.logout ?? {}));
  await page.route("**/api/v1/oauth/request", route => fulfil(route, options.request ?? { body: preview() }));
  await page.route("**/api/v1/oauth/consent", route => fulfil(route, options.consent ?? { body: { redirect_to: `${CALLBACK}?code=one&state=xyz` } }));
  await page.route("**/api/v1/auth/assistants", route => fulfil(route, options.own ?? { body: { enabled, can_manage: true, connections: rows } }));
  await page.route("**/api/v1/organization/ai-assistants", route => {
    if (route.request().method() !== "PUT") return fulfil(route, options.organization ?? { body: { enabled, connections: rows } });
    calls.push(`PUT ${route.request().postData()}`);
    if (options.put) return fulfil(route, options.put);
    enabled = route.request().postDataJSON().enabled;
    if (!enabled) rows = [];
    return fulfil(route, { body: { enabled, connections: rows } });
  });
  await page.route("**/api/v1/{auth/assistants,organization/ai-assistants}/*", route => {
    calls.push(`DELETE ${new URL(route.request().url()).pathname}`);
    rows = [];
    return route.fulfill({ status: 204 });
  });
  return calls;
}
