import * as Dialog from "@radix-ui/react-dialog";
import { X } from "@phosphor-icons/react";
import { useEffect, useRef, useState, type ReactNode, type RefObject } from "react";
import type { components } from "../../api/generated/schema";
import KeyValue from "../help/KeyValue";
import { TERMS } from "../../help/terms";
import { restoreFocus } from "../../lib/focus";
import "../../styles/projects.css";
import "../../styles/requisitions.css";
import "../../styles/tour.css";

type TourStep = components["schemas"]["OnboardingTour"]["steps"][number];
export type TourOutcome = "dismissed" | "completed";

const BUDGET_WORDS = ["allocated", "reserved", "committed", "actual", "available"] as const;

// Keyed by the generated union: a step id the server adds without copy fails `tsc` (E17-S08).
const STEPS: Record<TourStep, { title: string; body: ReactNode }> = {
  welcome: {
    title: "Welcome to XLR8 FLO",
    body: "The sidebar follows a capital project's life: Foundation sets up your organization, Plan holds projects and budgets, Demand holds requisitions and approvals, and Commit holds vendors, sourcing, purchase orders and assets. Press Command K or Control K to move anywhere.",
  },
  terms: {
    title: "Five words on every budget",
    body: (
      <>
        <dl>
          {BUDGET_WORDS.map((key) => (
            <KeyValue help={null} key={key} label={TERMS[key].term}>{TERMS[key].text}</KeyValue>
          ))}
        </dl>
        <p>Select the Info icon beside a label on any screen for the same help.</p>
      </>
    ),
  },
  request: {
    title: "Ask for what you need",
    body: "Open Requisitions under Demand and choose New requisition. Submitting a requisition for a project reserves its estimate against that project's budget.",
  },
  approve: {
    title: "Decide what waits for you",
    body: "Open Approvals under Demand. Your inbox lists every decision waiting for you.",
  },
  plan: {
    title: "Start a project",
    body: "Open Projects under Plan and choose Create project, or press C anywhere outside a text field.",
  },
  source: {
    title: "Ask vendors to quote",
    body: "Open Sourcing under Commit and choose New RFQ to invite vendors to quote on approved requisition lines.",
  },
  order: {
    title: "Turn awards into orders",
    body: "Open Purchase orders under Commit and choose Create purchase orders to draft orders from an approved award.",
  },
  administer: {
    title: "Set up how work flows",
    body: "Approval workflows, vendor questionnaires and the purchase-order sending domain are under Administration in Foundation.",
  },
  finish: { title: "You are set", body: "Take this tour again any time from the Account menu." },
};

type TourProps = {
  open: boolean;
  steps: TourStep[] | "loading" | "failed";
  onRetry: () => void;
  onClose: (outcome: TourOutcome) => void;
  returnFocusTo: HTMLElement | null;
};

export default function Tour({ open, steps, onRetry, onClose, returnFocusTo }: TourProps) {
  const primary = useRef<HTMLButtonElement>(null);
  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next) onClose("dismissed"); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="project-dialog-overlay" />
        <Dialog.Content
          className="project-dialog material-surface material-shadow req-dialog tour-dialog"
          data-shadow="lg"
          onOpenAutoFocus={(event) => { if (primary.current) { event.preventDefault(); primary.current.focus(); } }}
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            restoreFocus(returnFocusTo);
            if (!returnFocusTo?.isConnected) document.getElementById("main-content")?.focus();
          }}
        >
          {/* Keyed by mode: a fresh run or a successful retry starts at step 1 and focuses Next. */}
          <TourBody key={Array.isArray(steps) ? "ready" : steps} onClose={onClose} onRetry={onRetry} primary={primary} steps={steps} />
          <Dialog.Close aria-label="Close tour" className="grid-sheet-close"><X aria-hidden="true" weight="regular" /></Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function TourBody({ steps, onRetry, onClose, primary }: Pick<TourProps, "steps" | "onRetry" | "onClose"> & { primary: RefObject<HTMLButtonElement | null> }) {
  const [index, setIndex] = useState(0);
  // Content that replaces "loading" mounts after Radix's open focus ran, and a clicked Back unmounts on step 1:
  // keep focus on Next / Finish / Try again.
  useEffect(() => { if (steps !== "loading") primary.current?.focus(); }, [primary, steps, index]);

  const id = Array.isArray(steps) ? steps[index] : undefined;
  const step = id ? STEPS[id] : null;
  const total = Array.isArray(steps) ? steps.length : 0;
  const last = index === total - 1;

  if (step) {
    return (
      <>
        <p className="tour-progress">Step {index + 1} of {total}</p>
        <Dialog.Title>{step.title}</Dialog.Title>
        <Dialog.Description asChild><div>{step.body}</div></Dialog.Description>
        <div className="req-actions">
          {!last && <button type="button" onClick={() => onClose("dismissed")}>Skip tour</button>}
          {index > 0 && <button type="button" onClick={() => setIndex(index - 1)}>Back</button>}
          <button type="button" className="tour-next" ref={primary} onClick={() => (last ? onClose("completed") : setIndex(index + 1))}>
            {last ? "Finish" : "Next"}
          </button>
        </div>
      </>
    );
  }
  if (steps === "failed") {
    return (
      <>
        <Dialog.Title>Tour not loaded</Dialog.Title>
        <Dialog.Description>
          Nothing was changed. Check your connection and try again, or close this and open the tour later from the Account menu.
        </Dialog.Description>
        <div className="req-actions">
          <button type="button" className="tour-next" ref={primary} onClick={onRetry}>Try again</button>
          <button type="button" onClick={() => onClose("dismissed")}>Close</button>
        </div>
      </>
    );
  }
  return (
    <>
      <Dialog.Title>Tour</Dialog.Title>
      <Dialog.Description asChild><p role="status">Loading the tour…</p></Dialog.Description>
    </>
  );
}
