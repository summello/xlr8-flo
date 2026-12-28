import { useTenantStatus } from "../../lib/read-only";

/** A create or edit route opened directly in a suspended organization (tenant-status.md, TnSuspCreate). */
export default function ReadOnlyOrganization({ navigate }: { navigate: (href: string) => void }) {
  const ended = useTenantStatus().trial?.ended;
  return (
    <section aria-labelledby="read-only-title" className="empty-state">
      <h2 id="read-only-title">Read-Only Organization</h2>
      <p>{ended ? "Your trial has ended and your organization is read-only. Nothing can be created or changed." : "Your organization is suspended and read-only. Nothing can be created or changed until access is restored."}</p>
      <p><a href="/" onClick={(event) => { event.preventDefault(); navigate("/"); }}>Go to Home</a></p>
    </section>
  );
}
