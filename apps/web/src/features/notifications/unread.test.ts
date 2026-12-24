import { readFileSync, readdirSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const get = vi.fn();
const post = vi.fn();
vi.mock("../../api/client", () => ({ apiClient: { GET: (...args: unknown[]) => get(...args), POST: (...args: unknown[]) => post(...args) } }));

import { markAllRead, markRead, refreshUnread, resetUnread, safeLink, syncUnread, useUnreadCount } from "./unread";

const unreadCount = () => Number(renderToStaticMarkup(createElement(() => useUnreadCount())));

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("document", { cookie: "flo_csrf=tok" });
  get.mockReset().mockResolvedValue({ data: { items: [], next_cursor: null, unread_count: 3 } });
  post.mockReset().mockResolvedValue({ response: { ok: true } });
  resetUnread();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("unread count fetching (P4)", () => {
  it("fetches at most once per 60 s and issues no request on its own for 30 minutes", async () => {
    await refreshUnread();
    await refreshUnread();
    vi.advanceTimersByTime(30_000);
    await refreshUnread();
    expect(get).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(31_000);
    await refreshUnread();
    expect(get).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(30 * 60_000);
    expect(get).toHaveBeenCalledTimes(2);
    expect(get.mock.calls[0]![1]).toEqual({ params: { query: { unread: true, page_size: 1 } } });
  });

  it("has no setInterval or recurring setTimeout anywhere in the feature", () => {
    const dir = fileURLToPath(new URL(".", import.meta.url));
    const sources = readdirSync(dir).filter((name) => /\.tsx?$/.test(name) && !/\.test\./.test(name));
    expect(sources.length).toBeGreaterThan(1);
    for (const name of sources) expect(readFileSync(dir + name, "utf8"), name).not.toMatch(/setInterval|setTimeout/);
  });
});

describe("sign-out (E18-S13 P9)", () => {
  it("clears the count, lets the next person fetch at once, and drops the previous person's late answer", async () => {
    syncUnread(5);
    let answer: (value: unknown) => void = () => {};
    get.mockReturnValueOnce(new Promise((resolve) => { answer = resolve; }));
    const late = refreshUnread();
    resetUnread();
    expect(unreadCount()).toBe(0);
    answer({ data: { items: [], next_cursor: null, unread_count: 9 } });
    await late;
    expect(unreadCount()).toBe(0);
    await refreshUnread();
    expect(unreadCount()).toBe(3);
  });
});

describe("link guard (P3)", () => {
  it("accepts same-origin paths only", () => {
    expect(safeLink("/purchase-orders/1")).toBe(true);
    expect(safeLink("//evil.example")).toBe(false);
    expect(safeLink("https://evil.example/x")).toBe(false);
    expect(safeLink("/\\evil.example")).toBe(false);
    expect(safeLink("")).toBe(false);
  });
});

describe("writes (P5b)", () => {
  it("mark-read sends CSRF + Idempotency-Key and makes no GET", async () => {
    syncUnread(2);
    await markRead("abc");
    const [path, init] = post.mock.calls[0]!;
    expect(path).toBe("/api/v1/notifications/{id}/read");
    expect(init.headers["X-CSRF-Token"]).toBe("tok");
    expect(init.headers["Idempotency-Key"]).toMatch(/^[0-9a-f-]{36}$/);
    expect(get).not.toHaveBeenCalled();
  });

  it("mark-all retry after a 500 reuses the Idempotency-Key, then a new click gets a new one", async () => {
    post.mockResolvedValueOnce({ response: { ok: false } });
    expect(await markAllRead()).toBe(false);
    expect(await markAllRead()).toBe(true);
    expect(await markAllRead()).toBe(true);
    const keys = post.mock.calls.map(([, init]) => init.headers["Idempotency-Key"]);
    expect(keys[0]).toBe(keys[1]);
    expect(keys[2]).not.toBe(keys[1]);
    expect(post.mock.calls[0]![1].headers["X-CSRF-Token"]).toBe("tok");
  });

  it("a thrown request is a failure, not a crash", async () => {
    post.mockRejectedValueOnce(new Error("offline"));
    expect(await markAllRead()).toBe(false);
  });
});
