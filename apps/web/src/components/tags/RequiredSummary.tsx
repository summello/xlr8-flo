import { WarningCircle } from "@phosphor-icons/react";
import { useEffect, useRef } from "react";
import ErrorReference from "../ui/ErrorReference";
import { referenceOf } from "../../lib/support";
import { focusTags, requiredTagErrors } from "./required";
import type { TagDocumentType } from "./types";

/** Takes focus when the refused submit arrives; each line leads to the Tags card. */
export default function RequiredSummary({ problem, documentType }: { problem: unknown; documentType: TagDocumentType }) {
  const ref = useRef<HTMLElement>(null);
  useEffect(() => { ref.current?.focus(); }, [problem]);
  const missing = requiredTagErrors(problem, documentType);
  if (!missing) return null;
  const lines = [...missing.groups.values(), ...(missing.hidden ? [missing.hidden] : [])];
  return <section ref={ref} className="error-summary" role="alert" tabIndex={-1} aria-label={missing.summary}>
    <h2><WarningCircle aria-hidden="true" weight="regular" />{missing.summary}</h2>
    <ul>{lines.map(line => <li key={line}><a href="#tags-card-title" onClick={e => { e.preventDefault(); focusTags(); }}>{line}</a></li>)}</ul>
    <ErrorReference key={referenceOf(problem)} reference={referenceOf(problem)} />
  </section>;
}
