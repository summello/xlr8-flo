import { Flask, PauseCircle } from "@phosphor-icons/react";

import { formatDate } from "../../lib/format";
import "../ui/signal.css";

type Props = {
  demo: boolean;
  administrator: boolean;
  /** Grace end (ISO), or null when the organization is not suspended. */
  readOnlyUntil: string | null;
};

/** The rows of design-system/pages/tenant-status.md, suspended first. No control, no live region, no dismiss. */
export default function TenantStatusStrip({ demo, administrator, readOnlyUntil }: Props) {
  return (
    <div aria-label="Organization status" className="tenant-strip" role="region">
      {readOnlyUntil ? (
        <div className="tenant-row is-warning">
          <div className="sig is-warn">
            <PauseCircle aria-hidden="true" weight="regular" />
            <strong>Organization Suspended</strong>
          </div>
          <p>
            Read-only until {formatDate(readOnlyUntil)}.{" "}
            {administrator
              ? "Export what you need before then. To restore access, contact XLR8 FLO support."
              : "You can view and export, but not change anything. Ask your organization administrator."}
          </p>
        </div>
      ) : null}
      {demo ? (
        <div className="tenant-row is-info">
          <div className="sig is-info">
            <Flask aria-hidden="true" weight="regular" />
            <strong>Demo Organization</strong>
          </div>
          <p>Sample data, not for real purchasing.</p>
        </div>
      ) : null}
    </div>
  );
}
