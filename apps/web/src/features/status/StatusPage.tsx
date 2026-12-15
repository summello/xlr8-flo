import { useCallback, useEffect, useRef, useState } from "react";

import StatusPill from "../../components/status/StatusPill";
import type { StatusFor } from "../../components/status/map";
import type { StatusTone } from "../../components/status/tones";
import Signal from "../../components/ui/Signal";
import { formatDateTime } from "../../lib/format";
import { setPageTitle } from "../../lib/page-title";
import shipped from "./incidents.json";
import "./status.css";

export type Incident = {
  id: string;
  title: string;
  status: StatusFor<"incident">;
  started_at: string;
  affects_customer_data: boolean;
  confirmed_at: string | null;
  notified_at: string | null;
  updates: { at: string; text: string }[];
};

const PAST_WINDOW_MS = 90 * 24 * 60 * 60 * 1000;
const TIMEOUT_MS = 10_000;

function Entry({ incident }: { incident: Incident }) {
  return (
    <li className="status-incident">
      <h3>{incident.title}</h3>
      <StatusPill docType="incident" status={incident.status} />
      <p>
        Started <time dateTime={incident.started_at}>{formatDateTime(incident.started_at)}</time>
      </p>
      <ul>
        {[...incident.updates].sort((a, b) => b.at.localeCompare(a.at)).map((update) => (
          <li key={update.at}>
            <time dateTime={update.at}>{formatDateTime(update.at)}</time>: {update.text}
          </li>
        ))}
      </ul>
    </li>
  );
}

export function Incidents({ incidents, now }: { incidents: Incident[]; now: number }) {
  const newestFirst = [...incidents].sort((a, b) => Date.parse(b.started_at) - Date.parse(a.started_at));
  const open = newestFirst.filter((incident) => incident.status !== "resolved");
  // A resolved incident ages from its last update (when it was closed), else from its start.
  const past = newestFirst.filter(
    (incident) =>
      incident.status === "resolved" &&
      now - Math.max(...[incident.started_at, ...incident.updates.map((u) => u.at)].map((at) => Date.parse(at))) <= PAST_WINDOW_MS,
  );
  return (
    <section aria-labelledby="status-incidents">
      <h2 id="status-incidents">Incidents</h2>
      {open.length + past.length === 0 ? <p>No incidents reported.</p> : null}
      {open.length > 0 ? <ul className="status-list">{open.map((i) => <Entry key={i.id} incident={i} />)}</ul> : null}
      {past.length > 0 ? (
        <>
          <h2>Past incidents</h2>
          <ul className="status-list">{past.map((i) => <Entry key={i.id} incident={i} />)}</ul>
        </>
      ) : null}
    </section>
  );
}

type Health = "checking" | "up" | "down";
const HEALTH: Record<Health, { tone: StatusTone; label: string }> = {
  checking: { tone: "info", label: "Application: Checking" },
  up: { tone: "success", label: "Application: Operational" },
  down: { tone: "danger", label: "Application: Not Responding" },
};

/**
 * Public: no session, no shell, one `/api/healthz` per load or press. Never `/readyz` and never on a
 * timer: both wake the database and spend the free compute quota.
 */
export default function StatusPage() {
  const [health, setHealth] = useState<Health>("checking");
  const [now] = useState(() => Date.now());
  const busy = useRef(false);

  const check = useCallback(async () => {
    if (busy.current) return;
    busy.current = true;
    setHealth("checking");
    const abort = new AbortController();
    const timer = window.setTimeout(() => abort.abort(), TIMEOUT_MS);
    let next: Health = "down";
    try {
      // No cookie: a session would make the API read it from the database and could answer 401/403.
      const response = await fetch("/api/healthz", { credentials: "omit", cache: "no-store", signal: abort.signal });
      if (response.status === 200) next = "up";
    } catch {
      /* No answer is the answer. */
    }
    window.clearTimeout(timer);
    busy.current = false;
    setHealth(next);
  }, []);

  useEffect(() => {
    setPageTitle("Service Status");
    void check();
  }, [check]);

  return (
    <div className="status-page">
      <main>
        <h1>Service Status</h1>
        <section aria-labelledby="status-application">
          <h2 id="status-application">Application</h2>
          <Signal role="status" {...HEALTH[health]} />
          <p className={health === "checking" ? "status-pending" : undefined}>
            Checked just now from your browser. This checks that the application answers; it does not test the database.
          </p>
          {/* aria-disabled, not disabled: a disabled button would drop focus to the body. */}
          <button type="button" aria-disabled={health === "checking"} onClick={() => void check()}>Check again</button>
        </section>
        <Incidents incidents={shipped as Incident[]} now={now} />
        <section aria-labelledby="status-commitment">
          <h2 id="status-commitment">Security Incident Notification</h2>
          <p>
            If we confirm a security incident that affects your organization&apos;s data, we will email your organization
            administrators within 72 hours of confirming it, say what we know and what we are doing, and follow up as we
            learn more. We do not promise a resolution time on the current free-tier service.
          </p>
        </section>
        <p><a href="/sign-in">Go to sign in</a></p>
      </main>
    </div>
  );
}
