import { useEffect, useRef } from "react";

import { useTenantStatus } from "../../lib/read-only";
import ErrorReference from "../ui/ErrorReference";

const NOUNS: readonly [RegExp, string][] = [
  [/^\/requisitions/, "requisition"], [/^\/purchase-orders/, "purchase order"], [/^\/sourcing/, "RFQ"],
  [/^\/vendors/, "vendor request"], [/^\/projects/, "project"],
];

/** A write the server refused while this page was open: said once, focused, and the form beneath keeps its input. */
export default function RefusedWriteAlert({ path }: { path: string }) {
  const ref = useRef<HTMLDivElement>(null);
  const why = useTenantStatus().trial?.ended ? "The trial has ended and the organization is now read-only." : "The organization was suspended and is now read-only.";
  useEffect(() => {
    ref.current?.focus();
    // ponytail: the form answering the same refusal focuses its own summary; take focus back once. A focus
    // queue in lib/focus.ts is the upgrade if a form ever answers later than this.
    const again = window.setTimeout(() => ref.current?.focus(), 100);
    return () => window.clearTimeout(again);
  }, []);
  const document = NOUNS.find(([pattern]) => pattern.test(path))?.[1] ?? "change";
  return (
    <div className="refused-alert" ref={ref} role="alert" tabIndex={-1}>
      <p>
        Your {document} was not submitted. {why} Nothing was saved.
        What you typed is still on this page: copy anything you need before you leave.
      </p>
      <ErrorReference />
    </div>
  );
}
