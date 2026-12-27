import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { readFileSync } from "node:fs";
import type { IncomingMessage } from "node:http";
import type { Plugin, PreviewServer, ViteDevServer } from "vite";
import { defineConfig } from "vitest/config";

import type { components } from "./src/api/generated/schema.ts";

const PROJECT_STATUSES = [
  "draft",
  "approval_pending",
  "active",
  "deferred",
  "completed",
  "abandoned",
] as const;
const OWNERS = ["Avery Chen", "Jordan Singh", "Morgan Lee", "Riley Jones"] as const;
const GRID_PAGE_SIZE = 50;

type LoginRequest = components["schemas"]["LoginRequest"];
type ProblemDetails = components["schemas"]["ProblemDetails"];

type FixtureRow = {
  id: string;
  name: string;
  owner: string;
  reference: string;
  status: (typeof PROJECT_STATUSES)[number];
  units: number;
};

function fixtureRow(index: number): FixtureRow {
  const serial = String(index).padStart(5, "0");
  return {
    id: `project-${serial}`,
    name: `Capital project ${serial}`,
    owner: OWNERS[index % OWNERS.length]!,
    reference: `PRJ-${serial}`,
    status: PROJECT_STATUSES[index % PROJECT_STATUSES.length]!,
    units: index * 3,
  };
}

function cursorFor(offset: number): string {
  return Buffer.from(`offset:${offset}`).toString("base64url");
}

function offsetFor(cursor: string | null): number | null {
  if (cursor === null) return 0;
  try {
    const decoded = Buffer.from(cursor, "base64url").toString();
    const match = decoded.match(/^offset:(\d+)$/);
    return match === null ? null : Number(match[1]);
  } catch {
    return null;
  }
}

function gridFixture(): Plugin {
  const plugin = {
    configureServer(server: ViteDevServer | PreviewServer) {
      server.middlewares.use("/api/_dev/grid", (request, response) => {
        const url = new URL(request.url ?? "/", "http://grid.local");
        if (url.searchParams.get("page_size") !== String(GRID_PAGE_SIZE)) {
          response.statusCode = 400;
          response.end("page_size must be 50");
          return;
        }
        if (url.searchParams.get("fixture") === "error") {
          response.statusCode = 503;
          response.end("fixture unavailable");
          return;
        }

        const offset = offsetFor(url.searchParams.get("cursor"));
        if (offset === null) {
          response.statusCode = 400;
          response.end("invalid cursor");
          return;
        }
        const filter = url.searchParams.get("filter")?.toLocaleLowerCase() ?? "";
        const fixtureTotal = url.searchParams.get("fixture") === "empty" ? 0 : 10_000;
        const rows = Array.from({ length: fixtureTotal }, (_, itemIndex) => fixtureRow(itemIndex + 1))
          .filter((row) =>
            [row.reference, row.name, row.owner, row.status].some((value) =>
              value.toLocaleLowerCase().includes(filter),
            ),
          );
        const sort = url.searchParams.get("sort");
        const direction = url.searchParams.get("direction") === "desc" ? -1 : 1;
        if (sort !== null && ["reference", "name", "status", "owner", "units"].includes(sort)) {
          rows.sort((left, right) =>
            String(left[sort as keyof FixtureRow]).localeCompare(
              String(right[sort as keyof FixtureRow]),
              undefined,
              { numeric: true },
            ) * direction,
          );
        }

        const boundedOffset = Math.min(offset, Math.max(0, rows.length - 1));
        const pageRows = rows.slice(boundedOffset, boundedOffset + GRID_PAGE_SIZE);
        const lastOffset = Math.max(0, Math.floor(Math.max(0, rows.length - 1) / GRID_PAGE_SIZE) * GRID_PAGE_SIZE);
        response.setHeader("Content-Type", "application/json");
        response.end(
          JSON.stringify({
            lastCursor: rows.length > GRID_PAGE_SIZE ? cursorFor(lastOffset) : null,
            nextCursor:
              boundedOffset + GRID_PAGE_SIZE < rows.length
                ? cursorFor(boundedOffset + GRID_PAGE_SIZE)
                : null,
            previousCursor:
              boundedOffset > 0 ? cursorFor(Math.max(0, boundedOffset - GRID_PAGE_SIZE)) : null,
            rows: pageRows,
            startIndex: boundedOffset,
            total: rows.length,
          }),
        );
      });
    },
    name: "xlr8flo-grid-fixture",
  };
  // The browser suite also exercises these HTTP fixtures against the production preview.
  return { ...plugin, configurePreviewServer: plugin.configureServer };
}

async function requestBody(request: IncomingMessage): Promise<string> {
  const chunks: Buffer[] = [];
  for await (const chunk of request) {
    chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk));
  }
  return Buffer.concat(chunks).toString("utf8");
}

function formFixture(): Plugin {
  const plugin = {
    configureServer(server: ViteDevServer | PreviewServer) {
      server.middlewares.use("/api/v1/auth/login", (request, response, next) => {
        if (request.method !== "POST") {
          next();
          return;
        }

        void requestBody(request).then((rawBody) => {
          const body = JSON.parse(rawBody) as LoginRequest;
          if (body.email === "locked@example.com") {
            const problem: ProblemDetails = {
              correlation_id: "form-fixture-correlation",
              detail: "The account cannot accept a login while it is locked.",
              errors: [
                {
                  field: "email",
                  message: "This account is locked. Reset its password, then submit again.",
                },
              ],
              recovery: "Reset the password or enter another account email.",
              status: 422,
              title: "Validation failed",
              type: "https://xlr8flo.app/errors/validation_failed",
            };
            response.statusCode = 422;
            response.setHeader("Content-Type", "application/problem+json");
            response.end(JSON.stringify(problem));
            return;
          }

          response.statusCode = 204;
          response.end();
        });
      });
    },
    name: "xlr8flo-form-fixture",
  };
  // The browser suite also exercises these HTTP fixtures against the production preview.
  return { ...plugin, configurePreviewServer: plugin.configureServer };
}

// `vite preview` does not serve public/_headers; give it the production CSP so the e2e suite sees violations.
export function cspFromHeaders(headers: string): string {
  const block = headers.match(/^\/\*[ \t]*\r?\n((?:[ \t]+.*(?:\r?\n|$))*)/m)?.[1] ?? "";
  const csp = block.match(/^[ \t]*Content-Security-Policy:[ \t]*(.+)$/m)?.[1];
  if (csp === undefined) throw new TypeError("public/_headers /* block has no Content-Security-Policy");
  return csp.trim();
}

function productionCsp(): string {
  return cspFromHeaders(readFileSync(new URL("./public/_headers", import.meta.url), "utf8"));
}

// `vite --mode walkthrough` (docs/ops/acc-008-walkthrough.md): one origin in front of the real API,
// no fixtures. Every other mode keeps both fixtures; the e2e suite depends on them.
export default defineConfig(({ mode }) => {
  const walkthrough = mode === "walkthrough";
  const secret = process.env.ORIGIN_SHARED_SECRET ?? "";
  if (walkthrough && secret.length < 32) {
    throw new TypeError("ORIGIN_SHARED_SECRET must be at least 32 characters");
  }
  return {
    plugins: [
      react(),
      tailwindcss(),
      ...(walkthrough ? [] : [gridFixture(), formFixture()]),
    ],
    server: walkthrough
      ? {
          proxy: Object.fromEntries(
            [
              "/api",
              "/.well-known/oauth-authorization-server",
              "/.well-known/oauth-protected-resource/api/v1/mcp",
            ].map((path) => [
              path,
              {
                changeOrigin: false,
                headers: { "X-FLO-Origin-Secret": secret },
                target: "http://127.0.0.1:8000",
              },
            ]),
          ),
        }
      : {},
    preview: { headers: { "Content-Security-Policy": productionCsp() } },
    test: {
      exclude: ["e2e/**", "tests/a11y/**", "tests/e2e/**", "tests/review/**", "node_modules/**"],
    },
  };
});
