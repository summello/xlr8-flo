import Writable from "../../components/shell/Writable";
import { useCallback, useEffect, useState } from "react";
import Breakdown from "../../components/reporting/Breakdown";
import FilterFacet from "../../components/reporting/FilterFacet";
import { filterQuery, loadDimensions, type Dimension } from "../../components/reporting/filters";
import ExportBar from "../../components/reporting/ExportBar";
import { HOME_LIMIT, loadHome, sameCard, saveHome, type HomeCard } from "../../components/reporting/home";
import KpiRow from "../../components/reporting/KpiRow";
import NodeTables, { Link, type Node } from "../../components/reporting/NodeTables";
import ReportViews from "../../components/reporting/ReportViews";
import SharedViews from "../../components/reporting/SharedViews";
import TrendChart from "../../components/reporting/TrendChart";
import { MINE_LABEL, readView, writeView, type Target, type View } from "../../components/reporting/model";
import "../../styles/projects.css";
import "../../styles/dashboard.css";

/** Appends this node's key figures to the reader's own home dashboard; nothing else is written. */
function AddToHome({ target, name, navigate }: { target: Target; name: string; navigate: (href: string) => void }) {
  const [status, setStatus] = useState("");
  const add = async () => {
    setStatus("");
    const home = await loadHome();
    const card: HomeCard = { id: crypto.randomUUID(), name: name.slice(0, 120), card: "figures", scope: target };
    if (home?.cards.some(other => sameCard(other, card))) return setStatus("Already on your home dashboard.");
    if (home && home.cards.length >= HOME_LIMIT) return setStatus(`Your home dashboard is full (${HOME_LIMIT} cards).`);
    setStatus(home && await saveHome([...home.cards, card]) ? "Added to your home dashboard." : "Adding to your home dashboard failed. Try again.");
  };
  return <div className="dashboard-export">
    <Writable><button type="button" onClick={() => void add()}>Add to home</button></Writable>
    <span role="status">{status}</span>
    {status.startsWith("Added") && <Link href="/" navigate={navigate}>Go to Home</Link>}
  </div>;
}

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
  const mine = target.kind === "mine";
  const scoped = organization || mine;
  const orgDenied = useCallback(() => setDenied(403), []);
  const settleKpis = useCallback(() => setKpisDone(true), []);
  const settleTrend = useCallback(() => setTrendDone(true), []);
  const [dimensions, setDimensions] = useState<Dimension[] | null>();
  const [dimensionAttempt, setDimensionAttempt] = useState(0);
  const targetId = "id" in target ? target.id : undefined;
  useEffect(() => {
    if (target.kind === "project") return;
    let live = true;
    void loadDimensions().then(loaded => { if (live) setDimensions(loaded); });
    return () => { live = false; };
  }, [target.kind, targetId, dimensionAttempt]);
  const filters = filterQuery(target, view);

  if (denied) return <div className="dashboard"><p>{organization
    ? "This dashboard shows organisation-wide figures and needs a reporting grant for the whole organisation. Ask an organisation administrator for access."
    : mine ? "Your role does not include reporting. Ask an administrator if you need it."
    : denied === 404 ? "This report is not available. It does not exist, or you do not have access to it."
    : `Your role does not include reporting for this ${target.kind}.`}</p>
    {organization && <p><Link href="/reporting/mine" navigate={navigate}>See figures for your projects</Link></p>}
  </div>;
  return <div className="dashboard">
    <ReportViews target={target} navigate={navigate} />
    {target.kind !== "mine" && <SharedViews target={target} navigate={navigate} />}
    {target.kind !== "mine" && <ExportBar target={target} view={view} navigate={navigate} />}
    {target.kind !== "project" && <FilterFacet view={view} dimensions={dimensions} retry={() => setDimensionAttempt(n => n + 1)} navigate={navigate} />}
    {mine && <p>Figures cover only the projects you can read.</p>}
    {!scoped && <header className="dashboard-record">
      {node && "unit" in node && <><h2>{node.unit.code} {node.unit.name}</h2><Link href={node.unit.parent_id ? `/reporting/units/${node.unit.parent_id}` : "/reporting"} navigate={navigate}>Up</Link><AddToHome target={target} name={`${node.unit.code} ${node.unit.name}`} navigate={navigate} /></>}
      {node && "project" in node && <><h2>{node.project.number} {node.project.name}</h2><Link href={`/projects/${node.project.id}/dashboard`} navigate={navigate}>Project dashboard</Link><AddToHome target={target} name={`${node.project.number} ${node.project.name}`} navigate={navigate} /></>}
    </header>}
    <KpiRow target={target} audience={mine ? "operational" : undefined} label={mine ? `Key figures, ${MINE_LABEL.toLowerCase()}` : undefined} filters={filters} onDenied={scoped ? orgDenied : undefined} onSettled={settleKpis} />
    {/* Panels load in parallel and appear in page order, so a later one never pushes an earlier one down (CLS). */}
    <div hidden={!kpisDone}><TrendChart target={target} view={view} title={mine ? `Movement over time, ${MINE_LABEL.toLowerCase()}` : undefined} onView={onView} onDenied={scoped ? orgDenied : undefined} onSettled={settleTrend} /></div>
    <div hidden={!kpisDone || !trendDone}>{target.kind === "mine"
      ? <Link href="/projects" navigate={navigate}>Open the projects you can read</Link>
      : <NodeTables target={target} filters={filters} cursor={view.cursor} navigate={navigate} onCursor={onCursor} onNode={setNode} onDenied={setDenied} />}</div>
    {target.kind !== "project" && !!dimensions?.length && <div hidden={!kpisDone || !trendDone}><Breakdown target={target} view={view} dimensions={dimensions} navigate={navigate} /></div>}
  </div>;
}
