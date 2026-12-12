import { describe, expect, it } from "vitest";

import { LOCALES, localeLabel } from "./locales";

// E17-S06's regex (apps/api/src/flo/modules/identity/schemas.py _LOCALE).
const API_LOCALE = /^[a-z]{2,3}(-[A-Z][a-z]{3})?(-([A-Z]{2}|[0-9]{3}))?$/;

describe("locales (E24-S02 P3)", () => {
  it("every offered tag is accepted by the API", () => {
    for (const tag of LOCALES) expect(tag, tag).toMatch(API_LOCALE);
  });
  it("names a tag in English, with the tag", () => {
    expect(localeLabel("en-IN")).toBe("English (India) — en-IN");
  });
  it("shows a tag Intl cannot name as itself", () => {
    expect(localeLabel("not a tag")).toBe("not a tag");
  });
});
