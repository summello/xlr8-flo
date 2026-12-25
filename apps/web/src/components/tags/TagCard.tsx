import { useReadOnly } from "../../lib/read-only";
import { PencilSimple } from "@phosphor-icons/react";
import { useState } from "react";
import HelpTip from "../help/HelpTip";
import ErrorReference from "../ui/ErrorReference";
import Signal from "../ui/Signal";
import type { DocumentTagsState } from "./DocumentTags";
import Tag from "./Tag";
import TagEditSheet from "./TagEditSheet";
import { howMany, requiredWords, TAG_NOUN } from "./types";
import "../../styles/requisitions.css";
import "../../styles/approvals.css";
import "../../styles/tags.css";

/** `hideForbidden`: a vendor requester without `vendor.view` sees no card at all (E24-S08 B5). */
export default function TagCard({ tags, hideForbidden }: { tags: DocumentTagsState; hideForbidden?: boolean }) {
  const readOnly = useReadOnly();
  const [editing, setEditing] = useState(false);
  const [saved, setSaved] = useState(false);
  const { documentId, documentType } = tags;
  // Access that ended forgets what was loaded; any other failed refresh keeps it.
  const denied = !!tags.error && tags.status === 403;
  const data = tags.data;
  if (denied && editing) setEditing(false);
  // What was just saved replaces the choices on screen, so a failed refresh cannot bring the old ones back.
  const keep = (groups: Record<string, string[]>) => {
    if (data) tags.set({ ...data, groups: data.groups.map(g => ({ ...g, chosen: groups[g.id] ?? g.chosen })) });
    setSaved(true); setEditing(false); tags.reload();
  };
  if (!documentId || (hideForbidden && denied)) return null;
  return <section className="req-card tag-card" aria-labelledby="tags-card-title">
    <header className="req-card-head">
      <div className="tag-card-title"><h2 id="tags-card-title" tabIndex={-1}>Tags</h2><HelpTip term="document_tags" /></div>
      {data?.can_edit && data.groups.length > 0 && !readOnly && <button type="button" id="tags-edit" className="appr-button" onClick={() => { setSaved(false); setEditing(true); }}><PencilSimple aria-hidden="true" weight="regular" />Edit Tags</button>}
    </header>
    {tags.error && !data && !tags.loading ? <div role="alert"><p>Tags could not be loaded. Nothing was changed. Try again.</p><button type="button" className="appr-button" onClick={tags.reload}>Try Again</button><ErrorReference key={tags.reference} reference={tags.reference ?? null} /></div>
      : !data ? <div role="status" aria-label="Loading tags"><p className="req-skeleton req-skeleton-short" /></div>
      : data.groups.length === 0 ? <p>No tag groups are set up for {TAG_NOUN[documentType][1]}.</p>
      : <>
        {tags.error && !tags.loading && <div role="alert"><p>Tags could not be refreshed. These are the last ones loaded.</p><button type="button" className="appr-button" onClick={tags.reload}>Try Again</button><ErrorReference key={tags.reference} reference={tags.reference ?? null} /></div>}
        {!data.can_edit && <p className="field-help">You can view these tags but not change them.</p>}
        <ul className="tag-rows" role="list">{data.groups.map(group => {
          const chosen = group.tags.filter(t => group.chosen.includes(t.id));
          const missing = group.required && !data.final && chosen.length === 0 && !group.retired;
          return <li key={group.id}>
            <h3>{group.name}</h3>
            <p className="field-help">{howMany(group)}{group.required && !missing ? " · Required" : ""}</p>
            {missing && <Signal tone="warning" label={requiredWords(group)} />}
            {chosen.length === 0 ? <p>None chosen</p> : <ul className="tag-rows-chosen" role="list">{chosen.map(t => <li key={t.id}><Tag name={t.name} swatch={t.swatch} retired={t.retired} /></li>)}</ul>}
          </li>;
        })}</ul>
      </>}
    <p role="status" className="field-help">{saved ? "Tags saved." : ""}</p>
    {editing && data && <TagEditSheet documentType={documentType} documentId={documentId} options={data} reload={tags.reload}
      onClose={() => setEditing(false)} onSaved={keep} />}
  </section>;
}
