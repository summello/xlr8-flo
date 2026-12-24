import * as Dialog from "@radix-ui/react-dialog";
import { WarningCircle, X } from "@phosphor-icons/react";
import { useRef, useState, type FormEvent } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import HelpTip from "../help/HelpTip";
import { mutationHeaders } from "../requisitions/api";
import ErrorReference from "../ui/ErrorReference";
import Signal from "../ui/Signal";
import { focusTags } from "./required";
import Tag from "./Tag";
import { howMany, requiredWords, type TagDocumentType, type TagOptionGroup, type TagOptions } from "./types";

const FAILED = "Tags could not be saved. Nothing was changed. Your choices are still here. Try again.";
const GONE = "This document is no longer available.";

type Props = { documentType: TagDocumentType; documentId: string; options: TagOptions; reload: () => void; onClose: () => void; onSaved: (groups: Record<string, string[]>) => void };
type Failure = { message: string; fields: Record<string, string>; reference?: string | null };

const same = (a: readonly string[], b: readonly string[]) => a.length === b.length && a.every(id => b.includes(id));

export default function TagEditSheet({ documentType, documentId, options, reload, onClose, onSaved }: Props) {
  const [initial] = useState<Record<string, string[]>>(() => Object.fromEntries(options.groups.map(g => [g.id, g.chosen])));
  const [draft, setDraft] = useState(initial);
  const [problem, setProblem] = useState<Failure | null>(null);
  const [busy, setBusy] = useState(false);
  const form = useRef<HTMLFormElement>(null);
  const selected = (group: TagOptionGroup) => draft[group.id] ?? group.chosen;

  const save = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const changed = options.groups.filter(g => g.editable && !same(selected(g), initial[g.id] ?? g.chosen));
    if (changed.length === 0) { onClose(); return; }
    setBusy(true); setProblem(null);
    const groups = Object.fromEntries(changed.map(g => [g.id, selected(g)]));
    const result = await apiClient.PUT("/api/v1/documents/{document_type}/{document_id}/tags", {
      params: { path: { document_type: documentType, document_id: documentId } },
      headers: mutationHeaders(crypto.randomUUID()),
      body: { groups },
    }).catch(() => undefined);
    setBusy(false);
    if (result?.response.ok) { onSaved(groups); return; }
    const error = result?.error as components["schemas"]["ProblemDetails"] | undefined;
    const status = result?.response.status;
    // the server names groups and tags by id; the person knows them by name
    const names = options.groups.flatMap(g => [g, ...g.tags]);
    const words = (message: string) => names.reduce((text, n) => text.replaceAll(n.id, n.name), message);
    const fields = status === 422 ? Object.fromEntries((error?.errors ?? []).filter(e => e.field.startsWith("tags.")).map(e => [e.field.slice("tags.".length), words(e.message)])) : {};
    setProblem({ message: status === 404 ? GONE : Object.keys(fields).length ? "Tags were not saved. Your choices are still here." : FAILED, fields, reference: error?.correlation_id });
    if (error?.checks?.problem === "tag_forbidden") reload();
  };

  return <Dialog.Root open onOpenChange={open => { if (!open && !busy) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="appr-scrim" />
      <Dialog.Content className="appr-sheet tag-sheet" aria-describedby={undefined}
        onOpenAutoFocus={event => { event.preventDefault(); form.current?.querySelector<HTMLElement>("input:not(:disabled), button")?.focus(); }}
        onCloseAutoFocus={event => { event.preventDefault(); focusTags(); }}>
        <header className="appr-sheet-head">
          <div className="tag-card-title"><Dialog.Title>Edit Tags</Dialog.Title><HelpTip term="edit_tags" /></div>
          <Dialog.Close className="appr-close appr-button" aria-label="Close" disabled={busy}><X aria-hidden="true" />Close</Dialog.Close>
        </header>
        {problem && <section className="error-summary" role="alert">
          <p><WarningCircle aria-hidden="true" weight="regular" />{problem.message}</p>
          {Object.keys(problem.fields).length > 0 && <ul>{Object.entries(problem.fields).map(([id, message]) => <li key={id}>
            <a href={`#tag-group-${id}`} onClick={e => { e.preventDefault(); document.getElementById(`tag-group-${id}`)?.focus(); }}>{message}</a></li>)}</ul>}
          <ErrorReference key={problem.reference} reference={problem.reference ?? null} />
        </section>}
        {options.final && <p className="tag-banner">You can change a required tag but not clear it.</p>}
        <form ref={form} onSubmit={e => void save(e)}>
          {options.groups.map(group => {
            const chosen = selected(group);
            const legend = `${group.name} · ${howMany(group)}${group.required ? ", required" : ""}`;
            const error = problem?.fields[group.id];
            if (!group.editable) return <section key={group.id} className="tag-group" aria-label={legend}>
              <h3>{legend}</h3>
              {group.chosen.length === 0 ? <p>None chosen</p> : <ul className="tag-rows-chosen" role="list">{group.tags.filter(t => group.chosen.includes(t.id)).map(t => <li key={t.id}><Tag name={t.name} swatch={t.swatch} retired={t.retired} /></li>)}</ul>}
            </section>;
            const single = group.selection === "single";
            const keepOne = options.final && group.required;
            const pick = (ids: string[]) => setDraft(d => ({ ...d, [group.id]: ids }));
            return <fieldset key={group.id} id={`tag-group-${group.id}`} tabIndex={-1} disabled={busy} className="tag-group" aria-describedby={error ? `tag-group-${group.id}-error` : undefined}>
              <legend>{legend}</legend>
              {error && <p id={`tag-group-${group.id}-error`} className="field-error"><WarningCircle aria-hidden="true" weight="regular" />{error}</p>}
              {group.required && !options.final && chosen.length === 0 && <Signal tone="warning" label={requiredWords(group)} />}
              {group.tags.map(tag => {
                const checked = chosen.includes(tag.id);
                const locked = !single && keepOne && checked && chosen.length === 1;
                return <label key={tag.id} className="tag-option">
                  <input type={single ? "radio" : "checkbox"} name={`tag-${group.id}`} checked={checked} disabled={locked}
                    onChange={() => pick(single ? [tag.id] : checked ? chosen.filter(id => id !== tag.id) : [...chosen, tag.id])} />
                  <Tag name={tag.name} swatch={tag.swatch} retired={tag.retired} />
                  {locked && <span className="field-help">Required: keep at least one</span>}
                </label>;
              })}
              {single && !keepOne && <label className="tag-option"><input type="radio" name={`tag-${group.id}`} checked={chosen.length === 0} onChange={() => pick([])} />None</label>}
            </fieldset>;
          })}
          <footer className="appr-actions">
            <button type="button" className="appr-button" disabled={busy} onClick={onClose}>Cancel</button>
            <button type="submit" className="appr-button appr-primary" disabled={busy || problem?.message === GONE || !options.groups.some(g => g.editable)} aria-busy={busy || undefined}>{busy ? "Saving…" : "Save Tags"}</button>
          </footer>
        </form>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
