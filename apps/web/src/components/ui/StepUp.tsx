// Copied from E30-S14 (features/assistants/shared.tsx) for E30-S10 P8; whichever merges second drops the duplicate.
import * as Dialog from "@radix-ui/react-dialog";
import { Info } from "@phosphor-icons/react";
import { useRef, useState } from "react";

import { apiClient } from "../../api/client";
import { safeReturn, writeHeaders } from "../../features/auth/api";
import ErrorReference from "./ErrorReference";
import "../vendors/questionnaire/questionnaire.css";
import "./step-up.css";

export const needsStepUp = (response: Response) =>
  response.status === 403 && response.headers.get("WWW-Authenticate") === "step-up";

/** ai-assistants.md 1a: nothing renews a sign-in in place, so sign out, sign in, come back. */
export function StepUp({ className, googleHint }: { className: string; googleHint?: string }) {
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);

  async function again() {
    setBusy(true); setFailed(false);
    const back = safeReturn(window.location.pathname + window.location.search);
    try {
      const { response } = await apiClient.POST("/api/v1/auth/logout", { headers: writeHeaders() });
      if (response.ok || response.status === 401) {
        window.location.assign(`/sign-in?return=${encodeURIComponent(back)}`);
        return;
      }
    } catch { /* said below */ }
    setBusy(false); setFailed(true);
  }

  return <div className={className} role="alert">
    <strong><Info aria-hidden="true" /> Sign in again to continue</strong>
    <p>This needs a sign-in from the last 15 minutes. Nothing has changed yet.</p>
    {googleHint && <p>{googleHint}</p>}
    <button type="button" autoFocus disabled={busy} aria-busy={busy || undefined} onClick={() => void again()}>Sign In Again</button>
    {failed && <p>We could not sign you out, so you are still signed in. Check your connection and try again.<ErrorReference /></p>}
  </div>;
}

/** The existing confirmation dialog: the safe button takes first focus and focus returns on close. */
export function Confirm({ title, body, confirm, onClose, onConfirm }: {
  title: string; body: string; confirm: string; onClose: () => void; onConfirm: () => void;
}) {
  const cancel = useRef<HTMLButtonElement>(null);
  const [opener] = useState(() => document.activeElement as HTMLElement | null);
  return <Dialog.Root open onOpenChange={open => { if (!open) onClose(); }}>
    <Dialog.Portal>
      <Dialog.Overlay className="vq-scrim" />
      <Dialog.Content className="vq-dialog assistant-dialog" onOpenAutoFocus={event => { event.preventDefault(); cancel.current?.focus(); }}
        onCloseAutoFocus={event => { event.preventDefault(); if (opener?.isConnected) opener.focus(); }}>
        <Dialog.Title>{title}</Dialog.Title>
        <Dialog.Description>{body}</Dialog.Description>
        <div className="assistant-actions">
          <button type="button" ref={cancel} onClick={onClose}>Cancel</button>
          <button type="button" onClick={onConfirm}>{confirm}</button>
        </div>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
