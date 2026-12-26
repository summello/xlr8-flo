import Writable from "../components/shell/Writable";
import { ArrowDown, ArrowUp, Trash } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { apiClient } from "../api/client";
import HelpTip from "../components/help/HelpTip";
import { HOME_LIMIT, loadHome, sameCard, saveHome, scopeHref, type HomeCard } from "../components/reporting/home";
import KpiRow from "../components/reporting/KpiRow";
import { MINE_LABEL } from "../components/reporting/model";
import { Link } from "../components/reporting/NodeTables";
import PanelError from "../components/reporting/PanelError";
import TrendChart from "../components/reporting/TrendChart";
import { loadReportViews, reportViewHref, type ReportView } from "../components/reporting/views";
import FirstRun from "../components/trial/FirstRun";
import ReqField from "../components/requisitions/ReqField";
import "../styles/projects.css";
import "../styles/dashboard.css";
import "../styles/requisitions.css";

const icon = { "aria-hidden": true, weight: "regular" } as const;
type Report = { id: string; onSettled: (id: string) => void; onEmpty: (id: string) => void; navigate: (href: string) => void };

function Figures({ card, hidden, onDenied, id, onSettled, onEmpty, navigate }: Report & { card: Extract<HomeCard, { card: "figures" }>; hidden: boolean; onDenied: () => void }) {
  const settled = useCallback(() => onSettled(id), [id, onSettled]);
  const empty = useCallback(() => onEmpty(id), [id, onEmpty]);
  return <section aria-labelledby={`home-${id}`} hidden={hidden}>
    <h2 id={`home-${id}`}>{card.name}</h2>
    <KpiRow target={card.scope} audience="operational" label={`Key figures, ${card.name}`} onDenied={onDenied} onEmpty={empty} onSettled={settled} />
    <Link href={scopeHref(card.scope)} navigate={navigate}>Open report</Link>
  </section>;
}

function Trend({ view, hidden, id, onSettled, onEmpty, navigate }: Report & { view: ReportView; hidden: boolean }) {
  const settled = useCallback(() => onSettled(id), [id, onSettled]);
  const empty = useCallback(() => onEmpty(id), [id, onEmpty]);
  return <section hidden={hidden}>
    <TrendChart target={view.target} view={{ grain: view.grain, period: view.period, from: view.from, to: view.to, tags: view.tags, noValue: view.noValue }} title={view.name}
      onView={next => navigate(reportViewHref({ ...view, ...next }))} onEmpty={empty} onSettled={settled} />
    <Link href={reportViewHref(view)} navigate={navigate}>Open report</Link>
  </section>;
}

export default function Home({ navigate }: { navigate: (href: string) => void }) {
  // Above the dashboard whatever the dashboard does: loading, failed or not for this role (trial.md section 6).
  return <>
    <FirstRun navigate={navigate} />
    <HomeDashboard navigate={navigate} />
  </>;
}

function HomeDashboard({ navigate }: { navigate: (href: string) => void }) {
  // `undefined` while loading; `null` when it could not be loaded.
  const [page, setPage] = useState<{ cards: HomeCard[] | null; views: ReportView[] | null }>();
  const [attempt, setAttempt] = useState(0);
  const [reporting, setReporting] = useState<boolean>();
  const [settled, setSettled] = useState<ReadonlySet<string>>(new Set());
  const [empty, setEmpty] = useState<ReadonlySet<string>>(new Set());
  const [draft, setDraft] = useState<HomeCard[] | null>(null);
  const [choice, setChoice] = useState("mine");
  const [addError, setAddError] = useState<string>();
  const [saveFailed, setSaveFailed] = useState(false);
  const [status, setStatus] = useState("");
  const customise = useRef<HTMLButtonElement>(null);
  const editor = useRef<HTMLElement>(null);

  useEffect(() => {
    let live = true;
    void Promise.all([loadHome(), loadReportViews()]).then(([home, views]) => { if (live) setPage({ cards: home?.cards ?? null, views }); });
    return () => { live = false; };
  }, [attempt]);

  const cards = page?.cards;
  const hasFigures = !!cards?.some(card => card.card === "figures");
  // With no figures card nothing else says whether this person may report at all (D-55).
  useEffect(() => {
    if (!cards || hasFigures) return;
    let live = true;
    const answer = (allowed: boolean) => { if (live) setReporting(allowed); };
    void apiClient.GET("/api/v1/reporting/kpis/", { params: { query: { audience: "operational" } } }).then(result => answer(result.response.status !== 403), () => answer(true));
    return () => { live = false; };
  }, [cards, hasFigures]);

  const onDenied = useCallback(() => setReporting(false), []);
  const onFigures = useCallback((id: string) => { setReporting(old => old ?? true); setSettled(old => new Set(old).add(id)); }, []);
  const onSettled = useCallback((id: string) => setSettled(old => new Set(old).add(id)), []);
  const onEmpty = useCallback((id: string) => setEmpty(old => new Set(old).add(id)), []);

  if (!page) return <div className="dashboard"><div className="dashboard-kpis" data-count={6} aria-hidden="true">{Array.from({ length: 6 }, (_, i) => <div className="dashboard-kpi-skeleton" key={i} />)}</div></div>;
  if (!cards) return <div className="dashboard" tabIndex={-1}><PanelError message="Loading your home dashboard failed. Nothing was changed." retry={() => { setPage(undefined); setAttempt(n => n + 1); }} /></div>;
  if (reporting === false) return <div className="dashboard"><p>Your role does not include reporting. Use the menu or press Command K or Control K to move to your work.</p></div>;

  const viewOf = (card: HomeCard) => (card.card === "view" ? page.views?.find(view => view.id === card.viewId) : undefined);
  const gone = (card: HomeCard) => card.card === "view" && !viewOf(card);
  const done = (card: HomeCard) => gone(card) || settled.has(card.id);
  const nothing = cards.every(card => done(card) && (gone(card) || empty.has(card.id)));

  const open = () => {
    flushSync(() => { setDraft(cards); setAddError(undefined); setSaveFailed(false); setStatus(""); setChoice("mine"); });
    editor.current?.focus();
  };
  const close = (message: string) => {
    flushSync(() => { setDraft(null); setStatus(message); });
    customise.current?.focus();
  };
  const save = async (next: HomeCard[]) => {
    setSaveFailed(false);
    // Nothing changed: a PUT would only overwrite what another tab saved since this page loaded.
    if (JSON.stringify(next) === JSON.stringify(cards)) return close("");
    if (!(await saveHome(next))) return setSaveFailed(true);
    setPage({ ...page, cards: next });
    close("Home dashboard saved.");
  };
  const row = (index: number) => editor.current?.querySelectorAll("li")[index];
  // Reordering moves the DOM node, which drops focus: put it back on the same control of the same card.
  const move = (index: number, by: -1 | 1) => {
    const next = [...draft!];
    [next[index], next[index + by]] = [next[index + by]!, next[index]!];
    flushSync(() => setDraft(next));
    const moved = row(index + by);
    (moved?.querySelector<HTMLElement>(`[data-move="${by}"]`) ?? moved?.querySelector<HTMLElement>("[data-move]"))?.focus();
  };
  const remove = (index: number) => {
    const next = draft!.filter((_, i) => i !== index);
    flushSync(() => { setDraft(next); setAddError(undefined); });
    (next.length ? row(Math.min(index, next.length - 1))?.querySelector("button") : editor.current?.querySelector<HTMLElement>("[type='submit']"))?.focus();
  };
  const offered = (page.views ?? []).filter(view => !draft?.some(card => card.card === "view" && card.viewId === view.id));
  const selected = choice === "organization" || offered.some(view => `view:${view.id}` === choice) ? choice : "mine";
  const add = () => {
    const view = offered.find(item => `view:${item.id}` === selected);
    const id = crypto.randomUUID();
    const card: HomeCard = view ? { id, name: view.name.slice(0, 120), card: "view", viewId: view.id }
      : { id, name: selected === "organization" ? "Organisation" : MINE_LABEL, card: "figures", scope: { kind: selected === "organization" ? "organization" : "mine" } };
    const problem = draft!.length >= HOME_LIMIT ? `A home dashboard holds up to ${HOME_LIMIT} cards. Remove one to add another.`
      : draft!.some(other => sameCard(other, card)) ? "That card is already on your home dashboard." : undefined;
    setAddError(problem);
    if (!problem) { setDraft([...draft!, card]); setChoice("mine"); }
  };
  const note = (card: HomeCard) => (gone(card) ? (page.views ? " (saved report deleted)" : " (saved reports could not be loaded)") : empty.has(card.id) ? " (not available to you)" : "");

  return <div className="dashboard">
    <div className="grid-toolbar">
      <span role="status">{status}</span>
      {!draft && <>
        {/* Holds its space until we know this person may report, so nothing below moves. */}
        <Writable><button ref={customise} type="button" style={reporting ? undefined : { visibility: "hidden" }} onClick={open}>Customise</button></Writable>
        <HelpTip term="homeDashboard" />
      </>}
    </div>
    {draft && <section ref={editor} aria-label="Customise home dashboard" tabIndex={-1} className="dashboard">
      <ol className="home-cards">{draft.map((card, i) => <li key={card.id}>
        <span>{card.name}{note(card)}</span>
        {i > 0 && <button type="button" className="grid-icon-action" data-move={-1} aria-label={`Move ${card.name} up`} onClick={() => move(i, -1)}><ArrowUp {...icon} /></button>}
        {i < draft.length - 1 && <button type="button" className="grid-icon-action" data-move={1} aria-label={`Move ${card.name} down`} onClick={() => move(i, 1)}><ArrowDown {...icon} /></button>}
        <button type="button" className="grid-icon-action" aria-label={`Remove ${card.name}`} onClick={() => remove(i)}><Trash {...icon} /></button>
      </li>)}</ol>
      <form className="reporting-controls" noValidate onSubmit={e => { e.preventDefault(); add(); }}>
        <ReqField id="home-card" label="Card" help="Choose what to add to your home dashboard." error={addError} required={false}>
          {props => <select {...props} value={selected} onChange={e => { setChoice(e.target.value); setAddError(undefined); }}>
            <option value="mine">Key figures, your projects</option>
            <option value="organization">Key figures, organisation</option>
            {offered.map(view => <option key={view.id} value={`view:${view.id}`}>{view.name}</option>)}
          </select>}
        </ReqField>
        <button type="submit">Add</button>
      </form>
      {saveFailed && <PanelError message="Saving your home dashboard failed. Your changes are still here." retry={() => void save(draft)} />}
      <div className="reporting-stepper">
        <button type="button" onClick={() => void save(draft)}>Save</button>
        <button type="button" onClick={() => close("")}>Cancel</button>
      </div>
    </section>}
    {/* Stays mounted while customising: what a card may not show is learned here. */}
    <div className="dashboard" hidden={!!draft}>
      {reporting && nothing && <p>Nothing to show here yet. Choose Customise to add key figures or a saved report.</p>}
      {cards.map((card, i) => {
        // Cards load in parallel and appear in order, so a later one never pushes an earlier one down (CLS).
        const hidden = empty.has(card.id) || !cards.slice(0, i).every(done);
        if (card.card === "figures") return <Figures key={card.id} id={card.id} card={card} hidden={hidden} onDenied={onDenied} onSettled={onFigures} onEmpty={onEmpty} navigate={navigate} />;
        const view = viewOf(card);
        return view ? <Trend key={card.id} id={card.id} view={view} hidden={hidden} onSettled={onSettled} onEmpty={onEmpty} navigate={navigate} /> : null;
      })}
    </div>
  </div>;
}
