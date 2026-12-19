import { PencilSimple, Scales, Trophy } from "@phosphor-icons/react";
import StartEvaluation from "./StartEvaluation";
import CancelRfqDialog from "./CancelRfqDialog";
import ExtendDeadlineDialog from "./ExtendDeadlineDialog";
import SupersedeAwardDialog from "./SupersedeAwardDialog";
import type { Award, Rfq } from "./api";
import { useReadOnly } from "../../lib/read-only";

/** The detail header's actions, by state and by what the server says the caller may do. Later stories add theirs here (View Award). `award` is the RFQ's latest award, if any. */
export default function RfqHeaderActions({ rfq, award, onChanged, navigate }: { rfq: Rfq; award: Award | null; onChanged: (next: Rfq) => void; navigate: (href: string) => void }) {
  const readOnly = useReadOnly(); // TEN-007: only the writes go; compare and View Award are reads
  const go = (verb: "edit" | "amend", text: string) => <a key={verb} className="req-link-button" href={`/sourcing/rfqs/${rfq.id}/${verb}`} onClick={e => { e.preventDefault(); navigate(`/sourcing/rfqs/${rfq.id}/${verb}`); }}><PencilSimple aria-hidden="true" weight="regular" />{text}</a>;
  const compare = <a key="compare" className="req-link-button" href={`/sourcing/rfqs/${rfq.id}/comparison`} onClick={e => { e.preventDefault(); navigate(`/sourcing/rfqs/${rfq.id}/comparison`); }}><Scales aria-hidden="true" weight="regular" />Open Comparison</a>;
  const viewAward = <a key="award" className="req-link-button" href={`/sourcing/rfqs/${rfq.id}/award`} onClick={e => { e.preventDefault(); navigate(`/sourcing/rfqs/${rfq.id}/award`); }}><Trophy aria-hidden="true" weight="regular" />View Award</a>;
  const writes = readOnly ? [] : [
    rfq.status === "draft" && rfq.can_edit ? go("edit", "Edit") : null,
    rfq.status === "published" && rfq.can_edit ? <ExtendDeadlineDialog key="extend" rfq={rfq} onDone={onChanged} /> : null,
    rfq.status === "published" && rfq.can_edit ? go("amend", "Amend") : null,
    rfq.status === "published" && rfq.can_approve ? <CancelRfqDialog key="cancel" rfq={rfq} onDone={onChanged} /> : null,
    award?.status === "approved" && rfq.can_approve ? <SupersedeAwardDialog key="supersede" rfq={rfq} award={award} onDone={onChanged} /> : null,
    rfq.status === "closed" && rfq.can_edit ? <StartEvaluation key="start-evaluation" rfq={rfq} navigate={navigate} /> : null,
  ];
  const actions = [
    ...writes,
    rfq.status === "closed" || rfq.status === "under_evaluation" ? compare : null,
    rfq.status === "awarded" ? viewAward : null,
  ].filter(Boolean);
  return actions.length === 0 ? null : <div className="req-actions" role="group" aria-label="RFQ actions">{actions}</div>;
}
