import * as Dialog from "@radix-ui/react-dialog";
import { X } from "@phosphor-icons/react";
import { useId, useRef, useState } from "react";

import { apiClient } from "../../api/client";
import ErrorSummary from "../../components/form/ErrorSummary";
import { lastCorrelationId } from "../../lib/support";
import { writeHeaders } from "../auth/api";

/** SUP-002: message plus the page and last error reference. The tenant and person come from the session. */
export default function FeedbackDialog({ open, onOpenChange, onSent }: { open: boolean; onOpenChange: (open: boolean) => void; onSent: () => void }) {
  const uid = useId().replaceAll(":", "");
  const field = useRef<HTMLTextAreaElement>(null);
  const [message, setMessage] = useState("");
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [failure, setFailure] = useState<{ text: string; reference: string | null } | null>(null);
  const [busy, setBusy] = useState(false);
  // The path only, never the query string or hash (they can carry search terms and filters).
  const [route] = useState(() => window.location.pathname);
  const [reference] = useState(lastCorrelationId);

  async function send() {
    const text = message.trim();
    if (!text) { setFieldError("Enter a message."); setFailure(null); field.current?.focus(); return; }
    setBusy(true); setFieldError(null); setFailure(null);
    try {
      const { response, error } = await apiClient.POST("/api/v1/feedback", { body: { message: text, route, correlation_id: reference }, headers: writeHeaders() });
      if (response.status === 201) { setMessage(""); onSent(); onOpenChange(false); return; }
      const detail = (error as { detail?: string | null } | undefined)?.detail;
      setFailure({ text: response.status === 429 ? "You have sent a lot of feedback. Try again later." : detail ?? "Your feedback was not sent.", reference: response.headers.get("x-correlation-id") });
    } catch {
      setFailure({ text: "Check your connection and try again.", reference: null });
    } finally { setBusy(false); }
  }

  const errors = fieldError ? [{ fieldId: `${uid}-message`, label: "Message", message: fieldError }]
    : failure ? [{ fieldId: `${uid}-message`, label: "Feedback", message: `${failure.text} Your message is kept.` }] : [];
  return <Dialog.Root open={open} onOpenChange={next => { if (!busy || next) onOpenChange(next); }}>
    <Dialog.Portal><Dialog.Overlay className="project-dialog-overlay" />
      <Dialog.Content className="project-dialog material-surface material-shadow" data-shadow="lg">
        <Dialog.Title>Send Feedback</Dialog.Title>
        <Dialog.Description>Tell support what happened or what would help. Your organization and this page are included.</Dialog.Description>
        <ErrorSummary errors={errors} reference={fieldError ? null : failure?.reference ?? null} />
        <div className="req-field">
          <label className="t-label" htmlFor={`${uid}-message`}>Message</label>
          <textarea id={`${uid}-message`} ref={field} rows={5} maxLength={2000} required aria-invalid={fieldError ? true : undefined} aria-describedby={fieldError ? `${uid}-message-error` : undefined} value={message} onChange={event => setMessage(event.target.value)} />
          {fieldError && <p id={`${uid}-message-error`} className="field-error">{fieldError}</p>}
        </div>
        <p>Page: {route}</p>
        <p>Reference: {reference ?? "none"}</p>
        <div className="req-actions">
          <button type="button" onClick={() => onOpenChange(false)} disabled={busy}>Cancel</button>
          <button type="button" onClick={() => void send()} aria-busy={busy || undefined} disabled={busy}>{busy ? "Sending" : "Send"}</button>
        </div>
        <Dialog.Close aria-label="Close dialog" className="grid-sheet-close" disabled={busy}><X aria-hidden="true" weight="regular" /></Dialog.Close>
      </Dialog.Content>
    </Dialog.Portal>
  </Dialog.Root>;
}
