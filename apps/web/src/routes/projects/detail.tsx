import Writable from "../../components/shell/Writable";
import { useCallback, useEffect, useRef, useState } from "react";
import { apiClient } from "../../api/client";
import ProjectLoading from "../../components/projects/Loading";
import StatusPill from "../../components/status/StatusPill";
import ExpiredCodeBadge from "../../components/codes/ExpiredCodeBadge";
import SubstituteCodes from "../../components/codes/SubstituteCodes";
import Person from "../../components/ui/Person";
import { statusLabel } from "../../components/status/labels";
import Transitions from "../../components/projects/Transitions";
import Schedule from "../../components/projects/Schedule";
import Risks from "../../components/projects/Risks";
import Budget from "../../components/projects/Budget";
import DeleteDraftDialog from "../../components/drafts/DeleteDraftDialog";
import { mutationHeaders, type Problem } from "../../components/requisitions/api";
import { failure, label, type Project, type ProjectStatus, type Transition } from "../../components/projects/api";
import "../../styles/projects.css";
import KeyValue from "../../components/help/KeyValue";
import CustomFieldFacts from "../../components/customfields/CustomFieldFacts";
import type { HelpTermId } from "../../help/terms";
import ErrorReference from "../../components/ui/ErrorReference";
import { useDocumentTags } from "../../components/tags/DocumentTags";
import TagStrip from "../../components/tags/TagStrip";
import TagCard from "../../components/tags/TagCard";
import { TAG_TYPE } from "../../components/tags/types";
const OVERVIEW_HELP = { name: null, description: "description", department_code: "department", ledger_account_code: "ledger_account", currency: "currency", health: "health", percent_complete: "percent_complete", planned_start: "planned_start", planned_end: "planned_end", actual_start: "actual_start", actual_end: "actual_end", schedule_variance_days: "schedule_variance" } as const satisfies Record<string, HelpTermId | null>;
const tabs = ["overview", "schedule", "risks", "budget"] as const;
type Tab = typeof tabs[number];
function currentTab(): Tab {
  const value = new URLSearchParams(window.location.search).get("tab");
  return tabs.includes(value as Tab) ? value as Tab : "overview";
}
export default function ProjectDetail({ id, navigate, onLoaded }: { id: string; navigate: (href: string) => void; onLoaded: (project: Project, unit: string) => void }) {
  const statusRef = useRef<HTMLSpanElement>(null);
  const [project, setProject] = useState<Project | null>(null);
  const [options, setOptions] = useState<Transition[]>([]);
  const [tab, setTab] = useState<Tab>(currentTab);
  const [visited, setVisited] = useState<Set<Tab>>(() => new Set([currentTab()]));
  const [errors, setErrors] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const tags = useDocumentTags(TAG_TYPE.project, project ? id : null, project?.version);
  const load = useCallback(async () => {
    const results = await Promise.allSettled([
      apiClient.GET("/api/v1/projects/{id}", { params: { path: { id } } }),
      apiClient.GET("/api/v1/projects/{id}/transitions/available", { params: { path: { id } } }),
    ]);
    const problems: string[] = [];
    const record = results[0]; const transitions = results[1];
    if (record.status === "fulfilled" && record.value.data) {
      const data = record.value.data; setProject(data);
      onLoaded(data, data.bu_name ?? "Not available");
    } else problems.push(failure(record.status === "fulfilled" ? record.value.error : undefined, "Loading project"));
    if (transitions.status === "fulfilled" && transitions.value.data) setOptions(transitions.value.data);
    else problems.push(failure(transitions.status === "fulfilled" ? transitions.value.error : undefined, "Loading transitions"));
    setErrors(problems); setLoading(false);
  }, [id, onLoaded]);
  // load updates state only after network responses; this effect starts the request.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load(); }, [load]);
  useEffect(() => {
    const pop = () => { const next = currentTab(); setTab(next); setVisited(v => new Set([...v, next])); };
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, []);
  const activate = (next: Tab) => {
    const params = new URLSearchParams(window.location.search); params.set("tab", next);
    window.history.pushState(null, "", `${window.location.pathname}?${params}`);
    setTab(next); setVisited(v => new Set([...v, next]));
  };
  return <section className="projects project-detail">
    {loading && !project && tab === "overview" ? <ProjectLoading /> : loading && <p role="status">Loading project… Previously loaded details are preserved.</p>}
    {errors.length > 0 && <div role="alert">{errors.map(e => <p key={e}>{e}</p>)}<ErrorReference /><button onClick={() => { setLoading(true); void load(); }}>Retry project</button></div>}
    {project && <>
      <header className="project-record-heading"><p className="numeric">{project.number}</p><span ref={statusRef} role="group" tabIndex={-1} aria-label={"Project status: " + (statusLabel(project.status) ?? project.status)}><StatusPill docType="project" status={project.status as ProjectStatus} /></span>
        {project.codes_expired && <ExpiredCodeBadge />}
        <Writable>{project.can_substitute_codes && project.codes && <SubstituteCodes target="project" id={id} codes={project.codes} onDone={() => { setLoading(true); void load(); }} />}</Writable>
        <Writable>{project.status === "draft" && project.can_edit && <DeleteDraftDialog kind="Project" reference={project.number} onDone={() => navigate("/projects")}
          remove={async key => { const { response, error } = await apiClient.DELETE("/api/v1/projects/{id}", { params: { path: { id } }, headers: mutationHeaders(key) }); return { ok: response.ok, error: error as Problem | undefined }; }} />}</Writable></header>
      <TagStrip tags={tags} />
      <div role="tablist" aria-label="Project sections" className="project-tabs">{tabs.map((name, index) => <button key={name} type="button" id={`tab-${name}`} role="tab" aria-controls={`panel-${name}`} aria-selected={tab === name} tabIndex={tab === name ? 0 : -1} onClick={() => activate(name)} onKeyDown={e => {
        const next = e.key === "ArrowRight" ? tabs[(index + 1) % tabs.length] : e.key === "ArrowLeft" ? tabs[(index + tabs.length - 1) % tabs.length] : e.key === "Home" ? tabs[0] : e.key === "End" ? tabs[tabs.length - 1] : undefined;
        if (next) { e.preventDefault(); activate(next); document.getElementById(`tab-${next}`)?.focus(); }
      }}>{label(name)}</button>)}</div>
      {tabs.map(name => <div key={name} id={`panel-${name}`} role="tabpanel" aria-labelledby={`tab-${name}`} hidden={tab !== name} tabIndex={0}>
        {visited.has(name) && (name === "overview" ? <>
          <h2>Overview</h2><dl className="project-facts">
            <KeyValue label="Owner" help="owner"><Person name={project.owner_name} email={project.owner_email ?? "—"} /></KeyValue>
            <KeyValue label="Sponsors" help="sponsors">{project.sponsors?.length ? project.sponsors.map(s => <span key={s.id} className="req-sub"><Person name={s.name} email={s.email} /></span>) : "—"}</KeyValue>
            {(["name", "description", "department_code", "ledger_account_code", "currency", "health", "percent_complete", "planned_start", "planned_end", "actual_start", "actual_end", "schedule_variance_days"] as const).map(key => <KeyValue key={key} label={label(key)} help={OVERVIEW_HELP[key]}>{project[key] === null ? "—" : String(project[key])}</KeyValue>)}</dl>
          <CustomFieldFacts id={id} />
          <TagCard tags={tags} />
          <Writable><><h2>Available actions</h2><Transitions statusRef={statusRef} project={project} options={options} reload={() => { setLoading(true); void load(); }} onUpdated={data => { setProject(data); setLoading(true); void load(); }} /></></Writable>
        </> : name === "schedule" ? <><h2>Schedule</h2><Schedule id={id} /></> : name === "risks" ? <><h2>Risks</h2><Risks id={id} owner={project.owner_id} /></> : <><h2>Budget</h2><Budget id={id} /></>)}
      </div>)}
    </>}
  </section>;
}
