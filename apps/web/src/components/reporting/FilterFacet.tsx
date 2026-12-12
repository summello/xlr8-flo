import { useEffect, useRef, useState } from "react";
import HelpTip from "../help/HelpTip";
import { failure } from "../projects/api";
import Tag from "../tags/Tag";
import { checkDraft, filterLabels, type Dimension, type Draft } from "./filters";
import { writeView, type View } from "./model";
import PanelError from "./PanelError";

const draftOf = (view: View): Draft => ({ tags: view.tags ?? [], noValue: view.noValue ?? [] });
const toggle = (list: string[], id: string) => (list.includes(id) ? list.filter(other => other !== id) : [...list, id].sort());

/** `dimensions`: undefined while loading, null when loading failed. Boxes are a draft until Apply (P3). */
export default function FilterFacet({ view, dimensions, retry, navigate }: {
  view: View; dimensions: Dimension[] | null | undefined; retry: () => void; navigate: (href: string) => void;
}) {
  const key = JSON.stringify(draftOf(view));
  const [form, setForm] = useState({ key, draft: draftOf(view) });
  const [problems, setProblems] = useState<ReturnType<typeof checkDraft>>([]);
  const [status, setStatus] = useState("");
  const [refusals, setRefusals] = useState(0);
  const summary = useRef<HTMLDivElement>(null);
  // The form follows the URL (Back).
  if (form.key !== key) { setForm({ key, draft: draftOf(view) }); setProblems([]); }
  useEffect(() => { if (refusals) summary.current?.focus(); }, [refusals]);

  const { draft } = form;
  const count = draftOf(view).tags.length + draftOf(view).noValue.length;
  const { applied, unknown } = filterLabels(view, dimensions ?? []);
  const go = (next: Draft) => navigate(window.location.pathname + writeView({ ...view, tags: next.tags, noValue: next.noValue, cursor: undefined }));
  const set = (next: Partial<Draft>) => setForm({ key, draft: { ...draft, ...next } });
  const summaryId = "report-filter-problems";
  const fieldsetId = (groupId: string | null) => (groupId ? `report-filter-${groupId}` : "report-filter-form");

  return <details className="reporting-filters">
    <summary>{count ? `Filters (${count} applied)` : "Filters"}</summary>
    {/* Beside, not inside, the summary: a button nested in one is not operable by assistive technology. */}
    <HelpTip term="report_filter" />
    {dimensions === null && <div tabIndex={-1}><PanelError message={failure(undefined, "Loading the filters")} retry={retry} /></div>}
    {dimensions && unknown.length > 0 && <div role="alert">
      <p>{unknown.length} filter(s) in this address are not available to you and were not applied by the server.</p>
      <button type="button" onClick={e => {
        // This alert unmounts, so focus moves first and never falls to `body`.
        e.currentTarget.closest("details")?.querySelector("summary")?.focus();
        go({ tags: draftOf(view).tags.filter(id => !unknown.includes(id)), noValue: draftOf(view).noValue.filter(id => !unknown.includes(id)) });
      }}>Remove unavailable filters</button>
    </div>}
    {dimensions?.length === 0 && <p>No label group is a reporting dimension yet. An administrator can mark one in label group settings.</p>}
    {!!dimensions?.length && <form id="report-filter-form" tabIndex={-1} noValidate onSubmit={e => {
      e.preventDefault();
      const found = checkDraft(draft, dimensions);
      setProblems(found); setStatus("");
      if (found.length) return setRefusals(n => n + 1);
      if (JSON.stringify(draft) !== key) { go(draft); setStatus(`Filters applied: ${draft.tags.length + draft.noValue.length}.`); }
    }}>
      {applied.length > 0 && <p>Showing top-level projects, with all their sub-projects, that have: {applied.join("; ")}.</p>}
      {problems.length > 0 && <div role="alert" tabIndex={-1} ref={summary} id={summaryId}>
        <ul>{problems.map(problem => <li key={problem.message}><a href={`#${fieldsetId(problem.groupId)}`} onClick={e => { e.preventDefault(); document.getElementById(fieldsetId(problem.groupId))?.focus(); }}>{problem.message}</a></li>)}</ul>
      </div>}
      {dimensions.map(group => {
        const problem = problems.find(item => item.groupId === group.id);
        const errorId = `${fieldsetId(group.id)}-error`;
        return <fieldset key={group.id} id={fieldsetId(group.id)} tabIndex={-1} aria-describedby={problem ? errorId : undefined}>
          <legend>{group.name}</legend>
          {problem && <p className="grid-field-error" id={errorId}>{problem.message}</p>}
          {group.tags.filter(tag => !tag.retired || draft.tags.includes(tag.id) || view.tags?.includes(tag.id)).map(tag => <label key={tag.id}>
            <input type="checkbox" checked={draft.tags.includes(tag.id)} onChange={() => set({ tags: toggle(draft.tags, tag.id) })} />
            <Tag name={tag.name} swatch={tag.swatch} />{tag.retired && " (retired)"}
          </label>)}
          <label><input type="checkbox" value={group.id} checked={draft.noValue.includes(group.id)} onChange={() => set({ noValue: toggle(draft.noValue, group.id) })} />(No value)</label>
        </fieldset>;
      })}
      <div className="reporting-stepper">
        <button type="submit">Apply filters</button>
        <button type="button" onClick={() => {
          setForm({ key, draft: { tags: [], noValue: [] } }); setProblems([]);
          setStatus(count ? "Filters cleared." : "No filters are applied.");
          if (count) go({ tags: [], noValue: [] });
        }}>Clear filters</button>
      </div>
    </form>}
    <p role="status">{status}</p>
  </details>;
}
