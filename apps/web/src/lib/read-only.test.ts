import { afterEach, describe, expect, it, vi } from "vitest";

import { apiClient } from "../api/client";
import { DEFAULT_GRID_PREFERENCES, putServerGridPreferences } from "./grid-preferences";
import { applyOrganization, clearRefusal, isReadOnly, noticeRefusedWrite, tenantStatus } from "./read-only";

// Node has no cookie jar; without this the PUT arguments throw before the call and the test would pass by absence.
vi.mock("../features/auth/api", () => ({ writeHeaders: () => ({}) }));

const problem = (kind: string) => new Response(JSON.stringify({ checks: { problem: kind } }), { status: 403 });
const url = (path: string) => new URL(path, "http://localhost");
const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

afterEach(() => { clearRefusal(); applyOrganization(null); vi.restoreAllMocks(); });

describe("read-only organization (TEN-007)", () => {
  it("is read-only only while /me says suspended", () => {
    expect(isReadOnly()).toBe(false);
    applyOrganization({ access_ended: false, administrator: false, suspended: { read_only_until: "2026-12-31T00:00:00Z" } });
    expect(isReadOnly()).toBe(true);
    applyOrganization({ access_ended: false, administrator: false, suspended: null });
    expect(isReadOnly()).toBe(false);
  });

  it("a background grid-preference save sends no PUT while read-only and raises no alert", async () => {
    const put = vi.spyOn(apiClient, "PUT").mockResolvedValue({ response: { ok: true } } as never);
    applyOrganization({ access_ended: false, administrator: false, suspended: { read_only_until: "2026-12-31T00:00:00Z" } });
    expect(await putServerGridPreferences("g", DEFAULT_GRID_PREFERENCES)).toBe(false);
    expect(put).not.toHaveBeenCalled();
  });

  it("a refused write marks the page; a refused background write and a plain 403 do not", async () => {
    vi.spyOn(apiClient, "GET").mockResolvedValue({ data: undefined } as never);
    noticeRefusedWrite("PUT", url("/api/v1/me/grid-preferences/g"), problem("organization_suspended"));
    noticeRefusedWrite("PATCH", url("/api/v1/auth/me"), problem("organization_suspended"));
    noticeRefusedWrite("POST", url("/api/v1/requisitions"), new Response("{}", { status: 403 }));
    noticeRefusedWrite("GET", url("/api/v1/org/units"), problem("organization_suspended"));
    await flush();
    expect(isReadOnly()).toBe(false);
    noticeRefusedWrite("POST", url("/api/v1/requisitions"), problem("organization_suspended"));
    await flush();
    expect(isReadOnly()).toBe(true);
  });

  it("keeps the refusal, and the page's form, after /me answers suspended", async () => {
    const organization = { access_ended: false, administrator: false, suspended: { read_only_until: "2026-12-31T00:00:00Z" } };
    vi.spyOn(apiClient, "GET").mockResolvedValue({ data: { organization } } as never);
    applyOrganization({ ...organization, suspended: null });
    noticeRefusedWrite("POST", url("/api/v1/requisitions"), problem("organization_suspended"));
    await flush();
    expect(tenantStatus()).toMatchObject({ readOnlyUntil: organization.suspended.read_only_until, refused: true, keepForm: true });
    clearRefusal();
    expect(tenantStatus()).toMatchObject({ refused: false, keepForm: false });
  });
});
