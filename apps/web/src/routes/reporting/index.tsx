import { useCallback, useState } from "react";
import ExportBar from "../../components/reporting/ExportBar";
import KpiRow from "../../components/reporting/KpiRow";
import NodeTables, { Link, type Node } from "../../components/reporting/NodeTables";
import ReportViews from "../../components/reporting/ReportViews";
import TrendChart from "../../components/reporting/TrendChart";
import { readView, writeView, type Target, type View } from "../../components/reporting/model";
import "../../styles/projects.css";
import "../../styles/dashboard.css";

export default function ReportingDashboard({ target, navigate }: { target: Target; navigate: (href: string) => void }) {
  const [node, setNode] = useState<Node | null>(null);
  const [denied, setDenied] = useState<403 | 404 | null>(null);
  const [kpisDone, setKpisDone] = useState(false);
  const [trendDone, setTrendDone] = useState(false);
  const view = readView(window.location.search);
  const onView = (next: View) => navigate(window.location.pathname + writeView(next));
  const onCursor = useCallback((cursor: string | undefined, replace?: boolean) => {
    const href = window.location.pathname + writeView({ ...readView(window.location.search), cursor });
    if (replace) window.history.replaceState(window.history.state, "", href);
    // After a replace, navigating to the bare pathname only re-renders: it pushes nothing.
    navigate(replace ? window.location.pathname : href);
  }, [navigate]);
  const organization = target.kind === "organization";
  const orgDenied = useCallback(() => setDenied(403), []);
  const settleKpis = useCallback(() => setKpisDone(true), []);
  const settleTrend = useCallback(() => setTrendDone(true), []);

  if (denied) return <div className="dashboard"><p>{organization
    ? "This dashboard shows organisation-wide figures and needs a reporting grant for the whole organisation. Ask an organisation administrator for access."
    : denied === 404 ? "This report is not available. It does not exist, or you do not have access to it."
    : `Your role does not include reporting for this ${target.kind}.`}</p></div>;
  return <div className="dashboard">
    <ReportViews target={target} navigate={navigate} />
    <ExportBar target={target} view={view} navigate={navigate} />
    {!organization && <header className="dashboard-record">
      {node && "unit" in node && <><h2>{node.unit.code} {node.unit.name}</h2><Link href={node.unit.parent_id ? `/reporting/units/${node.unit.parent_id}` : "/reporting"} navigate={navigate}>Up</Link></>}
      {node && "project" in node && <><h2>{node.project.number} {node.project.name}</h2><Link href={`/projects/${node.project.id}/dashboard`} navigate={navigate}>Project dashboard</Link></>}
    </header>}
    <KpiRow target={target} onDenied={organization ? orgDenied : undefined} onSettled={settleKpis} />
    {/* Panels load in parallel and appear in page order, so a later one never pushes an earlier one down (CLS). */}
    <div hidden={!kpisDone}><TrendChart target={target} view={view} onView={onView} onDenied={organization ? orgDenied : undefined} onSettled={settleTrend} /></div>
    <div hidden={!kpisDone || !trendDone}><NodeTables target={target} cursor={view.cursor} navigate={navigate} onCursor={onCursor} onNode={setNode} onDenied={setDenied} /></div>
  </div>;
}
