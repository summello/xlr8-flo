import { Copy } from "@phosphor-icons/react";
import { useState } from "react";

import { lastCorrelationId } from "../../lib/support";

/**
 * SUP-001/OBS-006: "Reference <id>" with a Copy button. Text only; the id is opaque.
 * Without `reference` it snapshots the latest failed response id when first rendered.
 * ponytail: the snapshot can mis-attribute between two failures landing in the same tick;
 * sites that matter pass `reference`.
 */
export default function ErrorReference({ reference }: { reference?: string | null }) {
  const [snapshot] = useState(lastCorrelationId);
  const [copied, setCopied] = useState(false);
  // null = "this failure has no id" and must not borrow another request's.
  const id = reference === undefined ? snapshot : reference;
  if (!id) return null;
  return (
    <span className="error-reference">
      Reference <code>{id}</code>{" "}
      <button
        type="button"
        onClick={() => {
          void navigator.clipboard?.writeText(id).then(() => setCopied(true));
        }}
      >
        <Copy aria-hidden="true" weight="regular" /> Copy
      </button>
      <span aria-live="polite" className="visually-hidden">{copied ? "Reference copied" : ""}</span>
    </span>
  );
}
