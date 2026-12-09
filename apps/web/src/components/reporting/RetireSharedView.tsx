import * as Dialog from "@radix-ui/react-dialog";
import { X, XCircle } from "@phosphor-icons/react";
import { useRef, useState } from "react";
import { failure, type Problem } from "../requisitions/api";
import type { SharedView } from "./sharedViewsApi";
import "../../styles/projects.css";
import "../../styles/requisitions.css";

/** D-59: retiring is one-way, so it asks first. The DeleteDraftDialog pattern. */
export default function RetireSharedView({ view, onNothingSelected, retire, onDone }: {
  view: SharedView | undefined;
  onNothingSelected: () => void;
  /** Sends the retire with the given Idempotency-Key. */
  retire: (view: SharedView, key: string) => Promise<{ ok: boolean; status?: number; error?: Problem }>;
  onDone: (view: SharedView) => void;
}) {
  const [target, setTarget] = useState<SharedView | null>(null);
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const key = useRef<string | null>(null);
  const keep = useRef<HTMLButtonElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);

  const open = () => {
    if (view === undefined) return onNothingSelected();
    key.current = null;
    setMessage(null);
    setTarget(view);
  };

  const confirm = async () => {
    if (target === null) return;
    key.current ??= crypto.randomUUID(); // one key per attempt, reused on Try Again unless refused
    setBusy(true); setMessage(null);
    try {
      const result = await retire(target, key.current);
      if (result.ok) { setBusy(false); setTarget(null); onDone(target); return; }
      if (result.status !== undefined && result.status >= 400 && result.status < 500) key.current = null;
      setMessage(failure(result.error, "Retiring the view"));
    } catch {
      setMessage(failure(undefined, "Retiring the view"));
    }
    setBusy(false);
  };

  return <Dialog.Root open={target !== null} onOpenChange={next => { if (!next && !busy) setTarget(null); }}>
    <button type="button" ref={trigger} className="req-destructive" onClick={open}><XCircle aria-hidden="true" weight="regular" />Retire</button>
    <Dialog.Portal><Dialog.Overlay className="project-dialog-overlay" />
      <Dialog.Content role="alertdialog" className="project-dialog material-surface material-shadow req-dialog" data-shadow="lg"
        onOpenAutoFocus={e => { e.preventDefault(); keep.current?.focus(); }}
        onCloseAutoFocus={e => { e.preventDefault(); trigger.current?.focus(); }}
        onEscapeKeyDown={e => { if (busy) e.preventDefault(); }} onInteractOutside={e => { if (busy) e.preventDefault(); }}>
        <Dialog.Title>{message ? "Not retired" : "Retire shared view?"}</Dialog.Title>
        <Dialog.Description>{message ? `Nothing changed. ${message}` : `“${target?.name}” disappears from every reader's list. It is kept for audit and cannot be published again; to replace it, publish a new view.`}</Dialog.Description>
        <div className="req-actions">
          <button type="button" ref={keep} onClick={() => setTarget(null)} disabled={busy}>Keep view</button>
          <button type="button" className="req-destructive" onClick={() => void confirm()} aria-busy={busy || undefined} disabled={busy}><XCircle aria-hidden="true" weight="regular" />{busy ? "Retiring…" : message ? "Try Again" : "Retire view"}</button>
        </div>
        <Dialog.Close aria-label="Close dialog" className="grid-sheet-close" disabled={busy}><X aria-hidden="true" weight="regular" /></Dialog.Close>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
