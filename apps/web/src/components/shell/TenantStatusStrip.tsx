import { Flask } from "@phosphor-icons/react";

import "../ui/signal.css";

/** The demo row of design-system/pages/tenant-status.md. No control, no live region, no dismiss. */
export default function TenantStatusStrip() {
  return (
    <div aria-label="Organization status" className="tenant-strip" role="region">
      <div className="sig is-info">
        <Flask aria-hidden="true" weight="regular" />
        <strong>Demo Organization</strong>
      </div>
      <p>Sample data, not for real purchasing.</p>
    </div>
  );
}
