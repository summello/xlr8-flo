import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { recordResponse } from "../../lib/support";
import ErrorSummary from "./ErrorSummary";

const field = { fieldId: "title", label: "Title", message: "Enter a title" };

describe("ErrorSummary reference (E18-S13 P9)", () => {
  it("shows none for a check made in the browser, even after another request failed", () => {
    recordResponse(new Response(JSON.stringify({ correlation_id: "ref-other" }), { status: 500, headers: { "x-correlation-id": "ref-other" } }));
    expect(renderToStaticMarkup(<ErrorSummary errors={[field]} />)).not.toContain("ref-other");
  });

  it("shows the reference of the response that refused the field", () => {
    expect(renderToStaticMarkup(<ErrorSummary errors={[field, { ...field, fieldId: "b", reference: "ref-mine" }]} />)).toContain("ref-mine");
  });
});
