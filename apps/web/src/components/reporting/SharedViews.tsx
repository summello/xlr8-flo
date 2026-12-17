import Writable from "../shell/Writable";
import { ArrowRight, ArrowsClockwise, ShareNetwork } from "@phosphor-icons/react";
import { useCallback, useEffect, useId, useRef, useState, type FormEvent } from "react";

import HelpTip from "../help/HelpTip";
import { failure, type Problem } from "../requisitions/api";
import RetireSharedView from "./RetireSharedView";
import { readView, type Target } from "./model";
import { bodyFor, loadSharedViews, publishSharedView, retireSharedView, toReportView, updateSharedView, type SharedView } from "./sharedViewsApi";
import { reportViewHref } from "./views";
import ErrorReference from "../ui/ErrorReference";

const LOAD_FAILED = "Shared views could not be loaded. Your report is unaffected.";
const NONE_SELECTED = "Choose a shared view first. Your report is unchanged.";
const NO_NAME = "Name the shared view before publishing it. Your current report settings are preserved.";

// The server's order: lower-case name, then id.
const sorted = (views: SharedView[]) => [...views].sort((a, b) => {
  const [x, y] = [a.name.toLowerCase(), b.name.toLowerCase()];
  return x < y ? -1 : x > y ? 1 : a.id < b.id ? -1 : 1;
});

export default function SharedViews({ target, navigate }: { target: Target; navigate: (href: string) => void }) {
  const [views, setViews] = useState<SharedView[] | null>(null);
  const [canPublish, setCanPublish] = useState(false);
  const [loadFailed, setLoadFailed] = useState(false);
  const [selectedId, setSelectedId] = useState("");
  const [name, setName] = useState("");
  const [nameError, setNameError] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("");
  const publishKey = useRef<string | null>(null);
  const writing = useRef(false);
  const select = useRef<HTMLSelectElement>(null);
  const selectId = useId();
  const nameId = useId();
  const selected = views?.find((view) => view.id === selectedId);

  const settle = useCallback((loaded: Awaited<ReturnType<typeof loadSharedViews>>, retried = false) => {
    setLoadFailed(loaded === null);
    if (loaded === null) return setError(LOAD_FAILED);
    // Move focus before the Retry button unmounts, so it never falls to body.
    if (retried) { select.current?.focus(); setError(null); }
    setViews(loaded.views);
    setCanPublish(loaded.canPublish);
  }, []);
  const load = (retried = false) => loadSharedViews().then((loaded) => settle(loaded, retried));
  useEffect(() => { void loadSharedViews().then((loaded) => settle(loaded)); }, [settle]);

  const clear = () => { setError(null); setStatus(""); setNameError(false); };

  const open = () => {
    clear();
    const view = selected && toReportView(selected);
    if (!view) return setError(NONE_SELECTED);
    navigate(reportViewHref(view));
  };

  const publish = async (event: FormEvent) => {
    event.preventDefault();
    clear();
    const trimmed = name.trim();
    if (trimmed === "") return setNameError(true);
    if (writing.current) return;
    writing.current = true;
    publishKey.current ??= crypto.randomUUID();
    try {
      const { data, error: problem, response } = await publishSharedView(bodyFor(trimmed, target, readView(window.location.search)), publishKey.current);
      if (data) {
        publishKey.current = null;
        setViews((list) => list && sorted([...list.filter((view) => view.id !== data.id), data]));
        setName("");
        setStatus(`Published “${data.name}”. Everyone who can read this report now finds it under Shared view.`);
      } else {
        // A 5xx may have published: keep the key so a retry replays. A 4xx did not.
        if (response.status >= 400 && response.status < 500) publishKey.current = null;
        setError(failure(problem as Problem | undefined, "Publishing the view"));
      }
    } catch {
      setError(failure(undefined, "Publishing the view"));
    } finally {
      writing.current = false;
    }
  };

  const update = async () => {
    clear();
    if (!selected) return setError(NONE_SELECTED);
    if (writing.current) return;
    writing.current = true;
    try {
      const { data, error: problem, response } = await updateSharedView(selected, bodyFor(selected.name, target, readView(window.location.search)));
      if (data) {
        setViews((list) => list && list.map((view) => (view.id === data.id ? data : view)));
        setStatus(`Updated “${data.name}” to this report's settings.`);
      } else {
        setError(failure(problem as Problem | undefined, "Updating the view"));
        if (response.status === 409) await load();
      }
    } catch {
      setError(failure(undefined, "Updating the view"));
    } finally {
      writing.current = false;
    }
  };

  const retire = async (view: SharedView, key: string) => {
    clear();
    // After a 409 reload, Try Again carries the fresh version.
    const { data, error: problem, response } = await retireSharedView(views?.find((item) => item.id === view.id) ?? view, key);
    if (response.status === 409) await load();
    return { ok: data !== undefined, status: response.status, error: problem as Problem | undefined };
  };

  const retired = (view: SharedView) => {
    setViews((list) => list && list.filter((item) => item.id !== view.id));
    setSelectedId("");
    setStatus(`Retired “${view.name}”.`);
  };

  return (
    <div className="grid-toolbar reporting-shared-views">
      <div className="grid-saved-views">
        <div className="grid-view-picker">
          <label htmlFor={selectId}>Shared view</label>
          <HelpTip term="shared_view" />
          <select id={selectId} ref={select} onChange={(event) => setSelectedId(event.target.value)} value={selected ? selectedId : ""}>
            <option value="">{views === null && !loadFailed ? "Loading shared views…" : views?.length === 0 ? "No shared views yet" : "Choose a shared view"}</option>
            {views?.map((view) => <option key={view.id} value={view.id}>{view.name}</option>)}
          </select>
          <button onClick={open} type="button"><ArrowRight aria-hidden="true" weight="regular" />Open</button>
        </div>
        {canPublish && <Writable>
          <form className="grid-view-save" noValidate onSubmit={(event) => void publish(event)}>
            <label htmlFor={nameId}>Shared view name</label>
            <HelpTip term="shared_view_name" />
            <input
              aria-describedby={nameError ? `${nameId}-error` : undefined}
              aria-invalid={nameError || undefined}
              id={nameId}
              maxLength={60}
              onChange={(event) => setName(event.target.value)}
              placeholder="Name this shared view"
              value={name}
            />
            <button type="submit"><ShareNetwork aria-hidden="true" weight="regular" />Publish view</button>
            <button onClick={() => void update()} type="button"><ArrowsClockwise aria-hidden="true" weight="regular" />Update</button>
            <RetireSharedView view={selected} onNothingSelected={() => { clear(); setError(NONE_SELECTED); }} retire={retire} onDone={retired} />
            {nameError && <p className="grid-field-error" id={`${nameId}-error`} role="alert">{NO_NAME}</p>}
          </form>
        </Writable>}
      </div>
      {error !== null && <p className="grid-field-error" role="alert">{error}<ErrorReference /></p>}
      {loadFailed && <button onClick={() => void load(true)} type="button">Retry</button>}
      <p role="status">{status}</p>
    </div>
  );
}
