import { useEffect, useRef, useState, type ReactNode } from "react";

import { apiClient } from "../../api/client";
import { writeHeaders } from "../../features/auth/api";
import HelpTip from "../../components/help/HelpTip";
import ErrorReference from "../../components/ui/ErrorReference";
import GraduationCards from "../../components/operator/GraduationCards";
import GraduationSummary from "../../components/operator/GraduationSummary";
import GraduationTable from "../../components/operator/GraduationTable";
import type { Graduation } from "../../components/operator/model";
import { formatDateTime } from "../../lib/format";
import { NOT_FOUND_TITLE, setPageTitle } from "../../lib/page-title";
import "../../styles/operator.css";

type Props = { navigate: (href: string) => void; notFound: ReactNode };

/** The operator console (E20-S06): no tenant navigation. Loads on open and on Refresh only, never
 *  on a timer: an idle tab must not keep the database awake. */
export default function GraduationPage({ navigate, notFound }: Props) {
  const [data, setData] = useState<Graduation | null>(null);
  const [problem, setProblem] = useState<{ reference: string | null } | null>(null);
  const [missing, setMissing] = useState(false);
  const [busy, setBusy] = useState(true);
  const [load, setLoad] = useState(0);
  const [announce, setAnnounce] = useState("");
  const [signOutFailed, setSignOutFailed] = useState(false);
  const refresh = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    let active = true;
    const failed = (reference: string | null) => { setProblem({ reference }); setBusy(false); };
    void apiClient
      .GET("/api/v1/operator/graduation")
      .then(({ data: read, error, response }) => {
        if (!active) return;
        // the API answers 404 to everyone but the operator: show the ordinary not-found view
        if (response.status === 404) { setPageTitle(NOT_FOUND_TITLE); return setMissing(true); }
        if (!read) return failed(error?.correlation_id ?? null);
        setPageTitle("Graduation Triggers");
        setData(read);
        setBusy(false);
        if (load > 0) setAnnounce("Figures updated.");
      })
      .catch(() => { if (active) failed(null); });
    return () => { active = false; };
  }, [load]);

  function reload() {
    if (busy) return;
    setBusy(true);
    setProblem(null);
    setAnnounce("");
    setLoad(n => n + 1);
  }

  async function signOut() {
    setSignOutFailed(false);
    try {
      const { response } = await apiClient.POST("/api/v1/auth/logout", { headers: writeHeaders() });
      if (response.status === 204 || response.status === 401) return navigate("/sign-in");
    } catch { /* reported below */ }
    setSignOutFailed(true);
  }

  if (missing) return <main className="grad-page">{notFound}</main>;
  const unmeasured = data?.summary.not_measured ?? 0;
  return (
    <>
      <header className="grad-header">
        <strong>XLR8 FLO</strong>
        <button onClick={() => void signOut()} type="button">Sign out</button>
      </header>
      <main className="grad-page">
        {signOutFailed && <p role="alert">Sign out did not complete. Try again.<ErrorReference /></p>}
        {/* until the server has answered, nothing here may say what this address is */}
        <h1>{data ? "Graduation Triggers" : problem ? "Page Not Loaded" : "Loading"}</h1>
        {data && <p className="grad-note">Operator view across all tenants. Not shown to tenant users.</p>}
        <div className="grad-toolbar">
          {data && <span>Alerts at 60%, 80% and 90% of each limit</span>}
          {data && <HelpTip term="graduation" />}
          {data && <span className="grad-note">{`Updated ${formatDateTime(data.generated_at)}`}</span>}
          {/* aria-busy, not disabled: a disabled button drops keyboard focus */}
          <button aria-busy={busy} onClick={reload} ref={refresh} type="button">Refresh</button>
        </div>
        <p className="visually-hidden" role="status">{announce}</p>
        {problem && (
          <div className="grad-error" role="alert">
            <p>{data ? "Graduation figures" : "This page"} could not be loaded. Nothing was changed. Try again.</p>
            {/* this button unmounts: hand focus to Refresh, never the body (MASTER 8) */}
            <button onClick={() => { refresh.current?.focus(); reload(); }} type="button">Try Again</button>
            <ErrorReference reference={problem.reference} />
          </div>
        )}
        {!data && !problem && (
          <div aria-label="Loading" className="grad-loading" role="status">
            <div className="grad-cards">{[1, 2, 3].map(n => <span className="grad-skeleton is-card" key={n} />)}</div>
            {[1, 2, 3, 4, 5, 6, 7, 8, 9].map(n => <span className="grad-skeleton" key={n} />)}
          </div>
        )}
        {data && (
          <>
            <GraduationSummary summary={data.summary} />
            <GraduationCards data={data} />
            {unmeasured > 0 && (
              <p className="grad-note">
                {unmeasured === 1 ? "1 figure is not measured. Its reason is shown in its row." : `${unmeasured} figures are not measured. Their reasons are shown in each row.`}
              </p>
            )}
            <GraduationTable rows={data.triggers} />
          </>
        )}
      </main>
    </>
  );
}
