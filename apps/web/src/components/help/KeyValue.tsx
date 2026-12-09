import type { ReactNode } from "react";

import type { HelpTermId } from "../../help/terms";
import HelpTip from "./HelpTip";

/** A <dt>/<dd> pair whose label always says what it means; `help={null}` is the explicit "needs no explanation". */
export default function KeyValue({ label, help, children, className }: { label: ReactNode; help: HelpTermId | null; children: ReactNode; className?: string }) {
  return (
    <div>
      <dt>
        {label}
        {help === null ? null : <HelpTip term={help} />}
      </dt>
      <dd className={className}>{children}</dd>
    </div>
  );
}
