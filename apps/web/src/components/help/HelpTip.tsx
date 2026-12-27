import { Info } from "@phosphor-icons/react";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";

import { placeBelow, tokenPixels } from "../../lib/place-below";
import { TERMS, type HelpTermId } from "../../help/terms";
import Surface from "../ui/Surface";

const OPENED = "helptip:opened";

/** Toggletip: opens on click/Enter/Space, never on hover (WCAG 1.4.13). One open per page. */
export default function HelpTip({ term }: { term: HelpTermId }) {
  const { term: label, text } = TERMS[term];
  const id = useId();
  const [open, setOpen] = useState(false);
  const [host, setHost] = useState<Element | null>(null);
  const [pos, setPos] = useState<{ top: number; left: number } | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const bubble = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = () => setOpen(false);
    // Tabbing to the trigger can scroll the page, and that event arrives after a quick Enter: close only if the trigger moved.
    const at = trigger.current?.getBoundingClientRect();
    const onScroll = () => {
      const now = trigger.current?.getBoundingClientRect();
      if (now?.top !== at?.top || now?.left !== at?.left) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation(); // Esc closes the bubble only, never a dialog behind it
      setOpen(false);
      trigger.current?.focus();
    };
    const onDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!trigger.current?.contains(target) && !bubble.current?.contains(target)) setOpen(false);
    };
    const onOther = (event: Event) => {
      if ((event as CustomEvent<string>).detail !== id) setOpen(false);
    };
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onDown);
    document.addEventListener(OPENED, onOther);
    // ponytail: a fixed bubble detaches from its trigger on scroll or resize, so close; reposition if that proves annoying
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", close);
    document.dispatchEvent(new CustomEvent(OPENED, { detail: id }));
    return () => {
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener(OPENED, onOther);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", close);
    };
  }, [open, id]);

  useLayoutEffect(() => {
    if (!open || trigger.current === null || bubble.current === null) return;
    const anchor = trigger.current.getBoundingClientRect();
    const { width, height } = bubble.current.getBoundingClientRect();
    const gap = tokenPixels("--space-1");
    const pad = tokenPixels("--space-2");
    setPos(placeBelow(anchor, { width, height }, gap, pad, { width: window.innerWidth, height: window.innerHeight }));
  }, [open]);

  return (
    <>
      <button
        aria-controls={open ? id : undefined}
        aria-expanded={open}
        aria-label={`About ${label}`}
        className="help-tip"
        onClick={() => {
          setPos(null);
          // inside a modal dialog the bubble must live in the dialog, or the dialog's inert/aria-hidden covers it
          setHost(trigger.current?.closest('[role="dialog"]') ?? document.body);
          setOpen((value) => !value);
        }}
        ref={trigger}
        type="button"
      >
        <Info aria-hidden="true" weight="regular" />
      </button>
      {open
        ? createPortal(
            <div
              className="help-bubble"
              id={id}
              ref={bubble}
              style={{ top: pos?.top ?? 0, left: pos?.left ?? 0, visibility: pos === null ? "hidden" : undefined }}
            >
              <Surface className="help-bubble-body" role="status" shadow="md">
                {text}
              </Surface>
            </div>,
            host ?? document.body,
          )
        : null}
    </>
  );
}
