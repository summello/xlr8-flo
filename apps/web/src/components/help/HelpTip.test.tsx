import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import HelpTip from "./HelpTip";
import KeyValue from "./KeyValue";

describe("HelpTip", () => {
  it("renders a closed toggletip button named for its term, no bubble", () => {
    const out = renderToStaticMarkup(<HelpTip term="committed" />);
    expect(out).toContain('type="button"');
    expect(out).toContain('aria-label="About Commitment"');
    expect(out).toContain('aria-expanded="false"');
    expect(out).not.toContain("role=\"status\"");
  });
  it("KeyValue renders the label outside the trigger and nothing for help={null}", () => {
    expect(renderToStaticMarkup(<KeyValue label="Number" help={null}>1</KeyValue>)).not.toContain("<button");
    expect(renderToStaticMarkup(<KeyValue label="Owner" help="owner">x</KeyValue>)).toContain("About Owner");
  });
});
