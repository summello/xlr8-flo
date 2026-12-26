import type { Page } from "@playwright/test";

export const PASSWORD = "a disposable long passphrase";
export const TOKEN = "disposable-signup-fixture";
export const TRIAL = { days: 30, users: 3, projects: 10, storage_bytes: 104_857_600 };
const material = { secret: "JBSWY3DPEHPK3PXP", otpauth_uri: "otpauth://totp/FLO:user?secret=JBSWY3DPEHPK3PXP&issuer=FLO", recovery_codes: Array.from({ length: 8 }, (_, i) => `recovery-${i}-fixture`) };

export type Access = "signin" | "verified" | "enroll" | "verify" | "choose";
export type Answer = { status: number; body?: unknown; headers?: Record<string, string> } | "abort";
export type Sent = { key: string; body: unknown };
type Options = {
  access?: Access;
  config?: unknown;
  google?: Record<string, unknown>;
  /** By "METHOD /path-after-/api/v1". */
  answers?: Record<string, Answer>;
  /** Where Google sends the browser back to. */
  returnTo?: string;
};

/** Every endpoint the trial screens use. Unlisted calls answer 204. */
export async function stubTrial(page: Page, options: Options = {}) {
  const state = { access: options.access ?? ("signin" as Access), answers: { ...options.answers }, returnTo: options.returnTo ?? "/sign-up/company" };
  const sent: Sent[] = [];
  const google = { enabled: true, connected: null, has_password: null, ...options.google };
  const headers = { "Content-Type": "application/json", "Set-Cookie": "flo_csrf=test-csrf; Path=/; SameSite=Lax" };

  await page.route("https://accounts.google.com/**", (route) => {
    const origin = new URL(page.url()).origin;
    return route.fulfill({ contentType: "text/html", body: `<meta http-equiv="refresh" content="0;url=${origin}${state.returnTo}">` });
  });
  await page.route("**/api/v1/**", async (route) => {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    const key = `${request.method()} ${path}`;
    const json = (body: unknown, status = 200, extra: Record<string, string> = {}) => route.fulfill({ status, headers: { ...headers, ...extra }, body: JSON.stringify(body) });
    const none = () => route.fulfill({ status: 204, headers: { "Set-Cookie": headers["Set-Cookie"] } });
    if (request.method() !== "GET") sent.push({ key, body: request.postDataJSON() });
    const override = state.answers[key];
    if (override === "abort") return route.abort();
    if (override) return json(override.body ?? { type: "/fixture", status: override.status }, override.status, override.headers);
    if (key === "GET /auth/sessions") {
      if (state.access === "verified") return json([]);
      if (state.access === "signin") return json({ type: "/unauthorized", status: 401 }, 401);
      const [type, challenge] = state.access === "enroll" ? ["mfa-enrollment-required", "mfa-enroll"] : state.access === "verify" ? ["mfa-verification-required", "mfa"] : ["organization-selection-required", "org-select"];
      return json({ type: `/${type}`, status: 403 }, 403, { "WWW-Authenticate": challenge! });
    }
    if (key === "GET /signup/config") return json(options.config ?? { enabled: true, trial: TRIAL });
    if (key === "GET /auth/google") return json(google);
    if (key === "POST /auth/google/start") return json({ authorization_url: "https://accounts.google.com/o/oauth2/v2/auth?state=fixture" });
    if (key === "GET /signup/google") return json({ email: "ada@example.test", full_name: "Ada Fixture" });
    if (key === "POST /signup/google") { state.access = "enroll"; google.has_password = false as never; return none(); }
    if (key === "POST /signup" || key === "POST /signup/resend") return route.fulfill({ status: 202, headers: { "Set-Cookie": headers["Set-Cookie"] } });
    if (key === "POST /signup/verify") return json({ status: "verified" });
    if (key === "POST /auth/login") { state.access = "enroll"; google.has_password = true as never; return none(); }
    if (key === "POST /auth/mfa/enroll") return json(material);
    if (key === "POST /auth/mfa/confirm") { state.access = "verified"; return none(); }
    if (key === "POST /auth/logout") { state.access = "signin"; return none(); }
    return none();
  });
  return { sent, state };
}
