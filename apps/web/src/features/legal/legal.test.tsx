import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import LegalPage from "./LegalPage";
import { CONTACT_EMAIL, EFFECTIVE_DATE, ENTITY_NAME, GOVERNING_LAW, IN_FORCE, publishProblems } from "./legal";

describe("publishing gate (P1)", () => {
  it("the shipped values may be published as they stand", () => {
    expect(publishProblems(IN_FORCE, { ENTITY_NAME, CONTACT_EMAIL, GOVERNING_LAW, EFFECTIVE_DATE })).toEqual([]);
  });

  it("fails on a planted empty value once in force", () => {
    expect(publishProblems(true, { ENTITY_NAME: "Acme", CONTACT_EMAIL: " " })).toEqual(["CONTACT_EMAIL"]);
    expect(publishProblems(false, { ENTITY_NAME: "" })).toEqual([]);
  });

  it.each(["/terms", "/privacy", "/subprocessors"] as const)("%s says it is a draft", (path) => {
    expect(renderToStaticMarkup(<LegalPage path={path} />)).toContain("Draft. Not yet in force.");
  });
});

describe("content", () => {
  it("terms disclose the free-tier posture (LEG-003)", () => {
    const html = renderToStaticMarkup(<LegalPage path="/terms" />);
    for (const words of ["best-effort", "24 hours", "48 hours"]) expect(html).toContain(words);
  });

  it.each([
    [
      "/terms",
      [
        "After that, access ends and we archive your organization&#x27;s data.",
        "We do not delete an organization because it is suspended or inactive.",
        "We delete an organization only when its administrator asks in writing and we have verified the request, or when the law requires it.",
      ],
    ],
    [
      "/privacy",
      [
        "After that, its data is archived.",
        "We do not delete an organization because it is suspended or inactive.",
        "We delete it when its administrator asks in writing and we have verified the request, or when the law requires it.",
      ],
    ],
  ] as const)("%s says archived, and deleted only on request or legal order (D-71)", (path, sentences) => {
    const html = renderToStaticMarkup(<LegalPage path={path} />);
    for (const sentence of sentences) expect(html).toContain(sentence);
  });

  it("privacy states the backup retention the nightly backup enforces (PRIV-002)", () => {
    const html = renderToStaticMarkup(<LegalPage path="/privacy" />).replace(/\s+/g, " ");
    for (const sentence of [
      "daily copies are kept for 30 days and monthly copies for 365 days.",
      "attachments and imported files: each copy is kept for 365 days.",
    ])
      expect(html).toContain(sentence);
  });

  it("subprocessor page names the LEG-001 providers and GitHub", () => {
    const html = renderToStaticMarkup(<LegalPage path="/subprocessors" />);
    for (const name of ["Google Cloud", "Cloudflare", "Neon", "Resend", "GitHub"]) expect(html).toContain(`>${name}</h2>`);
  });

  it("privacy offers the DPA on request (LEG-002)", () => {
    expect(renderToStaticMarkup(<LegalPage path="/privacy" />)).toContain("Data Processing Agreement");
  });
});
