import { useCallback, useEffect, useRef, useState } from "react";

import type { HelpTermId } from "../../help/terms";
import SavedViews from "../grid/SavedViews";
import { readView, type Target } from "./model";
import { isReportView, loadReportViews, reportViewHref, saveReportViews, type ReportView } from "./views";
import ErrorReference from "../ui/ErrorReference";

const REPORT_VIEW_TERMS: { view: HelpTermId; name: HelpTermId } = { view: "report_view", name: "report_view_name" };
const LOAD_FAILED = "Saved views could not be loaded. Your report is unaffected.";
const NOT_LOADED = "Saved views have not loaded, so this view was not saved. Your report is unchanged. Retry loading, then save again.";
const NOT_SAVED = "This view was not saved. You can keep up to 50 saved views; if you have 50, delete one. Otherwise try again. Your report is unchanged.";
const NOT_DELETED = "This view was not deleted. Try again. Your report is unchanged.";

export default function ReportViews({ target, navigate }: { target: Target; navigate: (href: string) => void }) {
  const [views, setViews] = useState<ReportView[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const toolbar = useRef<HTMLDivElement>(null);

  const settle = useCallback((loaded: ReportView[] | null, retried = false) => {
    if (loaded === null) return setError(LOAD_FAILED);
    // Move focus before the Retry button unmounts, so it never falls to body.
    if (retried) toolbar.current?.querySelector("select")?.focus();
    setViews(loaded);
    setError(null);
  }, []);
  useEffect(() => { void loadReportViews().then((loaded) => settle(loaded)); }, [settle]);

  const write = async (next: ReportView[], failure: string) => {
    const saved = await saveReportViews(next);
    if (saved) setViews(next);
    setError(saved ? null : failure);
    return saved;
  };

  const save = async (name: string) => {
    // Without this guard a save would overwrite the views the client never received.
    if (views === null) {
      setError(NOT_LOADED);
      return false;
    }
    const { grain, period, from, to, tags, noValue } = readView(window.location.search);
    const view: ReportView = { id: crypto.randomUUID(), name, target, grain, period, ...(from ? { from } : {}), ...(to ? { to } : {}), ...(target.kind !== "project" && tags ? { tags } : {}), ...(target.kind !== "project" && noValue ? { noValue } : {}) };
    // A hand-edited URL can hold dates that would be dropped on the next load.
    if (!isReportView(view)) {
      setError(NOT_SAVED);
      return false;
    }
    return write([...views, view], NOT_SAVED);
  };

  return (
    <div className="grid-toolbar reporting-views" ref={toolbar}>
      <SavedViews
        onApply={(view) => navigate(reportViewHref(view))}
        onDelete={(id) => write((views ?? []).filter((view) => view.id !== id), NOT_DELETED)}
        onSave={save}
        preserved="Your current report settings are preserved."
        terms={REPORT_VIEW_TERMS}
        views={views ?? []}
      />
      {error === null ? undefined : <p className="grid-field-error" role="alert">{error}<ErrorReference /></p>}
      {error !== null && views === null ? <button onClick={() => void loadReportViews().then((loaded) => settle(loaded, true))} type="button">Retry</button> : undefined}
    </div>
  );
}
