import { apiClient } from "../../api/client";
import { writeHeaders } from "../../features/auth/api";
import { formatDate } from "../../lib/format";
import { useTenantStatus } from "../../lib/read-only";

/** Grace period over (TEN-007): no data, no export. Sign-in still works, so the person can leave or switch. */
export default function AccessEnded({ navigate }: { navigate: (href: string) => void }) {
  const { trial } = useTenantStatus();
  const leave = () => {
    void apiClient.POST("/api/v1/auth/logout", { headers: writeHeaders() })
      .then(() => navigate("/sign-in"), () => navigate("/sign-in"));
  };
  return (
    <main aria-labelledby="access-ended-title" id="main-content" tabIndex={-1}>
      <div className="page-heading"><h1 id="access-ended-title">Access Ended</h1></div>
      {trial?.ended
        ? <p>Your trial has ended and so has access to this organization. Its data is not deleted before {formatDate(trial.delete_not_before)}. Contact XLR8 FLO support to continue.</p>
        : <p>Access to this organization has ended. Contact XLR8 FLO support if you need it restored.</p>}
      <button className="form-submit" onClick={leave} type="button">Back to Sign In</button>
    </main>
  );
}
