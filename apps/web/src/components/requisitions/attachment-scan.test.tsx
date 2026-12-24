import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import { describe, expect, it } from "vitest";

import { renderToStaticMarkup } from "react-dom/server";

import AttachmentItem from "./AttachmentItem";
import type { Attachment } from "./api";
import { SCAN } from "./scan";

describe("scan status labels (E19-S04 P7)", () => {
  it("a basic-checks file reads Basic Checks Passed, never Clean, and has its link", () => {
    expect(SCAN.basic_checks_passed).toMatchObject({ word: "Basic Checks Passed", tone: "success", why: null });
  });
  it("the vendor sheet and the RFQ editor use these labels, not their own", () => {
    for (const path of ["../vendors/DocumentSheet.tsx", "../sourcing/editor/AttachmentsCard.tsx"]) {
      const source = readFileSync(fileURLToPath(new URL(path, import.meta.url)), "utf8");
      expect(source).toMatch(/import \{ SCAN \} from "[./]+\/requisitions\/scan"/);
      expect(source).not.toMatch(/const SCAN\b/);
    }
  });
  it("pending, quarantined and rejected keep their words and offer no link", () => {
    expect(SCAN.pending).toMatchObject({ word: "Scanning", tone: "info" });
    expect(SCAN.quarantined).toMatchObject({ word: "Quarantined", tone: "danger" });
    expect(SCAN.rejected).toMatchObject({ word: "Quarantined", tone: "danger" });
    for (const s of [SCAN.pending, SCAN.quarantined, SCAN.rejected]) expect(s.why).not.toBeNull();
  });
});

const file = (scan_status: Attachment["scan_status"]) => ({
  id: "11111111-1111-4111-8111-111111111111", display_name: "quote.pdf", media_type: "application/pdf",
  size_bytes: 2048, uploaded_by_name: "Dev Patel", uploaded_by_email: "dev@example.test", scan_status,
}) as Attachment;
const row = (status: Attachment["scan_status"]) => renderToStaticMarkup(<ul><AttachmentItem file={file(status)} /></ul>);

describe("the rendered row", () => {
  it("links only a file that may be opened and always shows the word", () => {
    expect(row("basic_checks_passed")).toContain('href="/api/v1/attachments/11111111-1111-4111-8111-111111111111/content"');
    expect(row("basic_checks_passed")).toContain("Basic Checks Passed");
    for (const [status, word] of [["pending", "Scanning"], ["quarantined", "Quarantined"], ["rejected", "Quarantined"]] as const) {
      const html = row(status);
      expect(html).not.toContain("<a ");
      expect(html).toContain(word);
      expect(html).toContain("<svg");
    }
  });
});
