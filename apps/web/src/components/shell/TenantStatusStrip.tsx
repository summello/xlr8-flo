import { Clock, Flask, PauseCircle, Warning } from "@phosphor-icons/react";

import type { components } from "../../api/generated/schema";
import { formatDate } from "../../lib/format";
import { usePreferences } from "../../lib/preferences";
import { daysLeft } from "../../lib/trial";
import "../ui/signal.css";

type Props = {
  demo: boolean;
  administrator: boolean;
  /** Grace end (ISO), or null when the organization is not suspended. */
  readOnlyUntil: string | null;
  trial?: components["schemas"]["TrialStatus"] | null;
};

const TRIAL_WINDOW = 14;
const URGENT = 3;

/** The rows of design-system/pages/tenant-status.md, suspended first. No control, no live region, no dismiss. */
export default function TenantStatusStrip({ demo, administrator, readOnlyUntil, trial }: Props) {
  const { timeZone } = usePreferences();
  // `ended` is true only when the trial's end caused the suspension, so it alone picks the trial row.
  const ended = trial?.ended && readOnlyUntil;
  const left = trial && !trial.ended && !readOnlyUntil ? daysLeft(trial.ends_at, new Date(), timeZone) : null;
  const counting = left !== null && left <= TRIAL_WINDOW;
  if (!readOnlyUntil && !demo && !counting) return null;
  const urgent = counting && left <= URGENT;
  return (
    <div aria-label="Organization status" className="tenant-strip" role="region">
      {ended ? (
        <div className="tenant-row is-warning">
          <div className="sig is-warn">
            <PauseCircle aria-hidden="true" weight="regular" />
            <strong>Trial Ended</strong>
          </div>
          <p>
            {administrator
              ? `Your data is safe. View and export it until ${formatDate(readOnlyUntil)}. To continue, contact XLR8 FLO support.`
              : `Your data is safe. You can view and export it until ${formatDate(readOnlyUntil)}, but not change anything. Ask your organization administrator.`}
          </p>
        </div>
      ) : null}
      {counting && trial ? (
        <div className={`tenant-row ${urgent ? "is-warning" : "is-info"}`}>
          <div className={`sig ${urgent ? "is-warn" : "is-info"}`}>
            {urgent ? <Warning aria-hidden="true" weight="regular" /> : <Clock aria-hidden="true" weight="regular" />}
            <strong>{left === 0 ? "Your Trial Ends Today" : `Your Trial Ends in ${left} ${left === 1 ? "Day" : "Days"}`}</strong>
          </div>
          <p>
            It ends on {formatDate(trial.ends_at)}. After that you can view and export for 30 days, but not change anything.{" "}
            {administrator ? "To continue, contact XLR8 FLO support." : "Ask your organization administrator about continuing."}
          </p>
        </div>
      ) : null}
      {readOnlyUntil && !ended ? (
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
