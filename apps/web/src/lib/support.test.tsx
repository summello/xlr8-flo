import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import ErrorSummary from "../components/form/ErrorSummary";
import PanelError from "../components/reporting/PanelError";
import ErrorReference from "../components/ui/ErrorReference";
import { lastCorrelationId, recordNoAnswer, recordResponse, referenceOf } from "./support";

const answer = (status: number, headers: Record<string, string> = {}) => new Response("{}", { status, headers });

describe("lastCorrelationId", () => {
  it("records the x-correlation-id header (never the body) of a failed response only", () => {
    // Header only: the body carries a different id, which must never be used.
    recordResponse(new Response(JSON.stringify({ correlation_id: "from-body" }), { status: 500, headers: { "x-correlation-id": "abc-123" } }));
    expect(lastCorrelationId()).toBe("abc-123");
    recordResponse(answer(200, { "x-correlation-id": "ok-1" }));
    expect(lastCorrelationId()).toBe("abc-123");
    recordResponse(answer(404));
    expect(lastCorrelationId()).toBe("abc-123");
    recordResponse(answer(503, { "x-correlation-id": "def-456" }));
    expect(lastCorrelationId()).toBe("def-456");
  });

  it("forgets the id when a later request got no answer, unless the page gave it up itself", () => {
    recordResponse(answer(500, { "x-correlation-id": "older" }));
    recordNoAnswer(new DOMException("stopped", "AbortError"));
    expect(lastCorrelationId()).toBe("older");
    recordNoAnswer(new TypeError("Failed to fetch"));
    expect(lastCorrelationId()).toBeNull();
  });

  it("reads the id off a problem body for a panel's own failure", () => {
    expect(referenceOf({ correlation_id: "p-1" })).toBe("p-1");
    expect(referenceOf(undefined)).toBeNull();
  });
});

describe("error surfaces show their reference", () => {
  it("ErrorReference renders the id with a Copy button and a polite live region; nothing without an id", () => {
    const html = renderToStaticMarkup(<ErrorReference reference="abc-123" />);
    expect(html).toContain("Reference <code>abc-123</code>");
    expect(html).toContain("Copy");
    expect(html).toContain('aria-live="polite"');
    recordResponse(answer(500, { "x-correlation-id": "snap-9" }));
    expect(renderToStaticMarkup(<ErrorReference />)).toContain("snap-9");
  });

  it("an explicit null reference renders nothing, even after an older failure was recorded", () => {
    recordResponse(answer(500, { "x-correlation-id": "old-request" }));
    expect(renderToStaticMarkup(<ErrorReference reference={null} />)).toBe("");
    expect(renderToStaticMarkup(<ErrorReference />)).toContain("old-request");
  });

  it("ErrorSummary and PanelError render the reference they are given, each its own", () => {
    const summary = renderToStaticMarkup(<ErrorSummary errors={[{ fieldId: "a", label: "A", message: "bad" }]} reference="sum-1" />);
    expect(summary).toContain("<code>sum-1</code>");
    const panels = [["one-1", "first"], ["two-2", "second"]].map(([id, message]) => renderToStaticMarkup(<PanelError message={message!} reference={id} retry={() => {}} />));
    expect(panels[0]).toContain("<code>one-1</code>");
    expect(panels[0]).not.toContain("two-2");
    expect(panels[1]).toContain("<code>two-2</code>");
    expect(panels[1]).not.toContain("one-1");
  });
});
