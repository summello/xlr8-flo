import type { Page } from "@playwright/test";

export const ETAG = '"7"';
export const ALL_STEPS = ["welcome", "terms", "request", "approve", "plan", "source", "order", "administer", "finish"];

export type TourStub = { patches: { body: unknown; headers: Record<string, string> }[]; tourRequests: number; failTour: boolean; holdNext?: Promise<void> };

/** `/me` with a tour state and an ETag, the steps route, and a recorded PATCH; /budget is a plain shell route. */
export async function stubTour(page: Page, state: string | undefined, steps = ALL_STEPS): Promise<TourStub> {
  const stub: TourStub = { patches: [], tourRequests: 0, failTour: false };
  await page.route("**/api/v1/**", async route => {
    const request = route.request();
    const path = new URL(request.url()).pathname;
    const headers = { "Set-Cookie": "flo_csrf=test-csrf; Path=/; SameSite=Lax" };
    const send = (json: unknown, extra: Record<string, string> = {}) => route.fulfill({ status: 200, headers: { ...headers, ...extra }, json });
    if (path === "/api/v1/auth/me" && request.method() === "PATCH") {
      stub.patches.push({ body: request.postDataJSON(), headers: request.headers() });
      return send({ identity_id: "11111111-1111-4111-8111-111111111111", onboarding_tour: (request.postDataJSON() as { onboarding_tour: string }).onboarding_tour }, { ETag: '"8"' });
    }
    if (path === "/api/v1/auth/me") return send({ identity_id: "11111111-1111-4111-8111-111111111111", ...(state ? { onboarding_tour: state } : {}) }, { ETag: ETAG });
    if (path === "/api/v1/me/onboarding-tour") {
      stub.tourRequests += 1;
      const gate = stub.holdNext;
      stub.holdNext = undefined;
      if (gate) await gate; // hold exactly one steps response
      if (stub.failTour) return route.fulfill({ status: 500, json: { type: "/internal", status: 500, correlation_id: "test", recovery: "Try again." } });
      return send({ steps });
    }
    if (path === "/api/v1/auth/organizations") return send({ items: [], current_org_id: "11111111-1111-4111-8111-111111111111" });
    if (path === "/api/v1/auth/sessions") return send([]);
    return route.fulfill({ status: 404, contentType: "application/problem+json", body: "{}" });
  });
  return stub;
}
