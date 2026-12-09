import { readFileSync } from "node:fs";

import { describe, expect, it } from "vitest";

import {
  createRecordSearch,
  SEARCH_ROUTES,
  searchNotice,
  type RecordSearch,
  type SearchType,
} from "./useRecordSearch";

type Reply = Awaited<ReturnType<Parameters<typeof createRecordSearch>[2] & object>>;

function harness() {
  const calls: { q: string; signal: AbortSignal; reply: (reply: Reply) => void; fail: () => void }[] = [];
  const states: RecordSearch[] = [];
  const type = createRecordSearch(
    5,
    (state) => states.push(state),
    (q, _limit, signal) =>
      new Promise<Reply>((reply, reject) => {
        calls.push({ q, signal, reply, fail: () => reject(new TypeError("offline")) });
      }),
  );
  return { calls, states, type };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 0));
const ok = (q: string): Reply => ({ data: { q, groups: [] }, response: new Response() });

describe("record search pacing", () => {
  it("sends nothing for fewer than 2 characters", () => {
    const { calls, states, type } = harness();
    type("");
    type("a");
    type("  a  ");
    expect(calls).toHaveLength(0);
    expect(states.at(-1)).toEqual({ state: "idle" });
  });

  it("sends exactly two requests while typing against a pending one, and ignores the older response", async () => {
    const { calls, states, type } = harness();
    for (const query of ["PO", "PO0", "PO00", "PO000", "PO0001", "PO00012"]) type(query);
    expect(calls.map((call) => call.q)).toEqual(["PO"]);

    calls[0]!.reply(ok("PO"));
    await settle();
    expect(calls.map((call) => call.q)).toEqual(["PO", "PO00012"]);
    expect(states.some((state) => state.state === "ready")).toBe(false);

    calls[1]!.reply(ok("PO00012"));
    await settle();
    expect(calls).toHaveLength(2);
    expect(states.at(-1)).toEqual({ state: "ready", result: { q: "PO00012", groups: [] } });
  });

  it("reports 429 with the Retry-After seconds, and 500 or a network failure as an error", async () => {
    const { calls, states, type } = harness();
    type("PO");
    calls[0]!.reply({ response: new Response(null, { status: 429, headers: { "Retry-After": "17" } }) });
    await settle();
    expect(states.at(-1)).toEqual({ state: "throttled", retryAfter: 17 });

    type("PO0");
    calls[1]!.reply({ response: new Response(null, { status: 500 }) });
    await settle();
    expect(states.at(-1)).toEqual({ state: "error" });

    type("PO00");
    calls[2]!.fail();
    await settle();
    expect(states.at(-1)).toEqual({ state: "error" });
  });

  it("aborts the pending request when the query is cleared, and drops its answer", async () => {
    const { calls, states, type } = harness();
    type("PO");
    type("");
    expect(calls[0]!.signal.aborted).toBe(true);
    calls[0]!.reply(ok("PO"));
    await settle();
    expect(states.at(-1)).toEqual({ state: "idle" });
  });
});

describe("search routes", () => {
  const root = readFileSync(new URL("../../routes/__root.tsx", import.meta.url), "utf8");
  const pattern = (name: string) => {
    const source = new RegExp(`^const ${name} = /(.+)/;$`, "m").exec(root)?.[1];
    if (source === undefined) throw new Error(`${name} is not in __root.tsx`);
    return new RegExp(source);
  };
  const id = "11111111-1111-4111-8111-111111111111";

  it.each<[SearchType, string]>([
    ["project", "PROJECT_PATH"],
    ["requisition", "REQUISITION_PATH"],
    ["rfq", "RFQ_PATH"],
    ["purchase_order", "PO_PATH"],
    ["vendor", "VENDOR_PATH"],
  ])("sends a %s hit to its detail route", (type, name) => {
    expect(pattern(name).exec(SEARCH_ROUTES[type](id))?.[1]).toBe(id);
  });
});

it("throttle notice never shows NaN when Retry-After is missing or not a number", () => {
  expect(searchNotice({ state: "throttled", retryAfter: 17 })).toBe("Too many searches. Try again in 17 s.");
  expect(searchNotice({ state: "throttled", retryAfter: Number.NaN })).toBe("Too many searches. Try again shortly.");
  expect(searchNotice({ state: "throttled", retryAfter: 0 })).toBe("Too many searches. Try again shortly.");
  expect(searchNotice({ state: "throttled" })).toBe("Too many searches. Try again shortly.");
});
