import type { Page } from "@playwright/test";

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
type Part = { n: number; file_name: string; size_bytes: number; sha256: string };
type Row = { id: string; status: string; error: string | null; created_at: string; finished_at: string | null; expires_at: string | null; parts: Part[] };

export const ready: Row = {
  id: ID(1), status: "done", error: null, created_at: "2026-12-10T09:00:00Z", finished_at: "2026-12-10T09:20:00Z", expires_at: "2026-12-17T09:20:00Z",
  parts: [
    { n: 1, file_name: "data-1.zip", size_bytes: 2_097_152, sha256: "a".repeat(64) },
    { n: 2, file_name: "files-1.zip", size_bytes: 52_428_800, sha256: "b".repeat(64) },
  ],
};
export const failed: Row = { ...ready, id: ID(2), status: "failed", error: "The file for attachment 7 is missing from storage.", parts: [], created_at: "2026-12-09T09:00:00Z" };

/** In-memory stand-in for the E18-S07 API; the stub, not the browser, decides conflicts and denial. */
export async function stubDataExport(page: Page, opts: { rows?: Row[]; denied?: boolean; conflict?: boolean; refuse?: Record<string, string> } = {}) {
  const state = { rows: opts.rows ?? [], writes: [] as { method: string; path: string; headers: Record<string, string> }[], downloads: [] as string[] };
  await page.route("**/api/v1/**", async route => {
    const req = route.request(), path = new URL(req.url()).pathname, method = req.method();
    const send = (body: unknown, status = 200) => route.fulfill({ status, contentType: "application/json", body: JSON.stringify(body) });
    if (path === "/api/v1/auth/sessions" || path === "/api/v1/master/currency") return send([]);
    if (path === "/api/v1/auth/organizations") return send({ items: [], current_org_id: ID(900) });
    if (path === "/api/v1/organization/export" && opts.denied) return send({ detail: "Not allowed.", checks: {} }, 403);
    if (path === "/api/v1/organization/export" && method === "GET") return send(state.rows);
    if (path === "/api/v1/organization/export" && method === "POST") {
      state.writes.push({ method, path, headers: req.headers() });
      if (opts.refuse) return send({ detail: "You do not have permission.", checks: opts.refuse }, 403);
      if (opts.conflict) return send({ detail: "An export is already running. Wait for it to finish.", checks: { problem: "export_in_progress" } }, 409);
      const queued: Row = { id: ID(3), status: "queued", error: null, created_at: "2026-12-17T09:00:00Z", finished_at: null, expires_at: null, parts: [] };
      state.rows = [queued, ...state.rows];
      return send(queued, 202);
    }
    const part = path.match(/^\/api\/v1\/organization\/export\/([^/]+)\/parts\/(\d+)$/);
    if (part) {
      if (opts.refuse) return send({ detail: "You do not have permission.", checks: opts.refuse }, 403);
      state.downloads.push(`${part[1]}/${part[2]}`);
      return route.fulfill({ status: 200, contentType: "application/zip", headers: { "Content-Disposition": `attachment; filename="${part[2] === "1" ? "data-1.zip" : "files-1.zip"}"` }, body: "PK" });
    }
    return send([]);
  });
  return state;
}
