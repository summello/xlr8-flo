import { CheckCircle } from "@phosphor-icons/react";
import { useEffect, useState } from "react";

import { apiClient } from "../../api/client";
import { useTenantStatus } from "../../lib/read-only";
import "../ui/signal.css";

const STEPS = [
  { key: "project", title: "Create a Project", line: "A project holds the budget that requisitions draw on.", action: "Create Project", href: "/projects/new" },
  { key: "vendor", title: "Add a Vendor", line: "You buy from vendors that have been approved.", action: "Add Vendor", href: "/vendors/new" },
  { key: "workflow", title: "Publish an Approval Workflow", line: "It decides who approves what before money moves.", action: "Open Workflows", href: "/admin/approval-workflows" },
] as const;
type Done = Record<(typeof STEPS)[number]["key"], boolean>;

/** A list that cannot be read leaves its step without a tick. */
async function done(): Promise<Done> {
  const quiet = <T,>(read: Promise<T>) => read.catch(() => undefined);
  const [projects, vendors, workflows] = await Promise.all([
    quiet(apiClient.GET("/api/v1/projects", { params: { query: { page_size: 1 } } })),
    quiet(apiClient.GET("/api/v1/vendors", { params: { query: { limit: 1 } } })),
    quiet(apiClient.GET("/api/v1/workflows")),
  ]);
  return {
    project: Boolean(projects?.data?.rows.length),
    vendor: Boolean(vendors?.data?.rows.length),
    // ponytail: only the first page (50) is read, so a published workflow beyond it is missed; page through if a
    // trial can ever hold that many.
    workflow: Boolean(workflows?.data?.rows.some((item) => item.published_version !== null)),
  };
}

/** trial.md section 6: for the administrator of a running trial. No dismiss control, nothing stored. */
export default function FirstRun({ navigate }: { navigate: (href: string) => void }) {
  const { trial, administrator, readOnlyUntil } = useTenantStatus();
  const show = Boolean(trial && !trial.ended && !readOnlyUntil && administrator);
  const [ticks, setTicks] = useState<Done | null>(null);
  useEffect(() => {
    if (!show) return;
    let active = true;
    void done().then((found) => { if (active) setTicks(found); });
    return () => { active = false; };
  }, [show]);
  if (!show || !ticks) return null;
  const count = STEPS.filter((step) => ticks[step.key]).length;
  if (count === STEPS.length) return <p className="sig is-ok"><CheckCircle aria-hidden="true" weight="regular" />Setup is complete: you have a project, a vendor and an approval workflow.</p>;
  return (
    <section aria-labelledby="first-run-heading" className="first-run">
      <div className="first-run-head"><h2 id="first-run-heading">Getting Started</h2><span>{count} of {STEPS.length} done</span></div>
      <ul>{STEPS.map((step) => <li key={step.key}>
        <div><h3>{step.title}</h3><p>{step.line}</p></div>
        {ticks[step.key]
          ? <span className="sig is-ok"><CheckCircle aria-hidden="true" weight="regular" />Done</span>
          : <button type="button" onClick={() => navigate(step.href)}>{step.action}</button>}
      </li>)}</ul>
    </section>
  );
}
