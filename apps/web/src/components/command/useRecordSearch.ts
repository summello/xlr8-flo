import { useEffect, useRef, useState } from "react";

import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";

export type SearchType = components["schemas"]["SearchType"];
type SearchResult = components["schemas"]["SearchResult"];

export type RecordSearch = {
  state: "idle" | "loading" | "ready" | "throttled" | "error";
  result?: SearchResult;
  retryAfter?: number;
};

export const SEARCH_ROUTES: Record<SearchType, (id: string) => string> = {
  project: (id) => `/projects/${id}`,
  requisition: (id) => `/requisitions/${id}`,
  rfq: (id) => `/sourcing/rfqs/${id}`,
  purchase_order: (id) => `/purchase-orders/${id}`,
  vendor: (id) => `/vendors/${id}`,
};

/** The API's own bounds on `q` (E17-S01). */
export const MIN_QUERY = 2;
export const MAX_QUERY = 100;

export const searchPageHref = (query: string) => `/search?q=${encodeURIComponent(query)}`;

export function searchNotice({ state, retryAfter }: RecordSearch): string | null {
  if (state === "loading") return "Searching records…";
  if (state === "throttled") {
    // Retry-After may be absent or an HTTP date; only a positive number of seconds is shown.
    return retryAfter !== undefined && Number.isFinite(retryAfter) && retryAfter > 0
      ? `Too many searches. Try again in ${retryAfter} s.`
      : "Too many searches. Try again shortly.";
  }
  if (state === "error") return "Record search is unavailable. Actions and navigation still work.";
  return null;
}

const fetchRecords = (q: string, limit: number, signal: AbortSignal) =>
  apiClient.GET("/api/v1/search", { params: { query: { q, limit } }, signal });

type Request = (
  q: string,
  limit: number,
  signal: AbortSignal,
) => Promise<{ data?: SearchResult; response: Response }>;

/**
 * Feed it every keystroke. At most one request is in flight; when it settles, the latest query is
 * sent if it differs. The round trip is the pacing, so there is no timer.
 */
export function createRecordSearch(
  limit: number,
  emit: (next: RecordSearch) => void,
  request: Request = fetchRecords,
) {
  let latest = "";
  let flight: AbortController | null = null;

  const send = (q: string) => {
    const controller = new AbortController();
    flight = controller;
    void request(q, limit, controller.signal)
      .then(
        ({ data, response }): RecordSearch => {
          if (data) return { state: "ready", result: data };
          if (response.status !== 429) return { state: "error" };
          return { state: "throttled", retryAfter: Number(response.headers.get("Retry-After")) };
        },
        (): RecordSearch => ({ state: "error" }),
      )
      .then((next) => {
        if (controller.signal.aborted) return;
        flight = null;
        if (latest !== q) send(latest);
        else emit(next);
      });
  };

  return (query: string) => {
    latest = query.trim().slice(0, MAX_QUERY);
    if (latest.length < MIN_QUERY) {
      flight?.abort();
      flight = null;
      emit({ state: "idle" });
      return;
    }
    emit({ state: "loading" });
    if (flight === null) send(latest);
  };
}

export function useRecordSearch(query: string, limit: number): RecordSearch {
  const [search, setSearch] = useState<RecordSearch>({ state: "idle" });
  const feed = useRef<(query: string) => void>(null);
  const trimmed = query.trim();

  useEffect(() => {
    const next = createRecordSearch(limit, setSearch);
    feed.current = next;
    return () => next(""); // aborts the pending request
  }, [limit]);
  useEffect(() => feed.current?.(trimmed), [trimmed, limit]);

  // State trails the query by one render; never show "idle" for a searchable query, or the reverse.
  if (trimmed.length < MIN_QUERY) return { state: "idle" };
  return search.state === "idle" ? { state: "loading" } : search;
}
