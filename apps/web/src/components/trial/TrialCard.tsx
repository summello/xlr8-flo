import { formatDate } from "../../lib/format";
import { usePreferences } from "../../lib/preferences";
import { daysLeft, megabytes } from "../../lib/trial";
import type { components } from "../../api/generated/schema";
import KeyValue from "../help/KeyValue";

type Organization = components["schemas"]["OrganizationStatus"];

/** trial.md section 7: what is included, never how much is used (no endpoint reports that). */
export default function TrialCard({ organization }: { organization: Organization }) {
  const { timeZone } = usePreferences();
  const trial = organization.trial;
  if (!trial) return null;
  const left = daysLeft(trial.ends_at, new Date(), timeZone);
  const { users, projects, storage_bytes, monthly_emails } = trial.limits;
  return (
    <section aria-labelledby="trial-heading" className="preferences-card" id="trial">
      <h2 id="trial-heading">Your Trial</h2>
      <dl className="project-facts">
        <KeyValue label={trial.ended ? "Ended" : "Ends"} help={null}>
          {formatDate(trial.ends_at)}{trial.ended ? "" : left === 0 ? " (today)" : ` (in ${left} ${left === 1 ? "day" : "days"})`}
        </KeyValue>
        <KeyValue label="Included" help={null}>{`${users} users, ${projects} projects, ${megabytes(storage_bytes)} MB of files and ${monthly_emails} emails a month`}</KeyValue>
        <KeyValue label="Afterwards" help={null}>
          {organization.suspended ? `Read-only until ${formatDate(organization.suspended.read_only_until)}.` : "Read-only for another 30 days."}{" "}
          If you do not continue, we delete its data no earlier than {formatDate(trial.delete_not_before)} and email you first. Financial and audit records stay, with names removed.
        </KeyValue>
        <KeyValue label="To Continue" help={null}>{organization.administrator ? "Contact XLR8 FLO support." : "Ask your organization administrator."}</KeyValue>
      </dl>
    </section>
  );
}
