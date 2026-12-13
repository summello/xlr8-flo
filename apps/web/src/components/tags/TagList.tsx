import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";

import type { components } from "../../api/generated/schema";
import { placeBelow, tokenPixels } from "../../lib/place-below";
import Surface from "../ui/Surface";
import Tag from "./Tag";

type DocumentTag = components["schemas"]["DocumentTagRead"];
const INLINE = 3; // TAG-015; MASTER §2.4 "max 3 tags rendered inline in a grid row"

/** Order is the order given (the server's). Retired tags render like any other: history is not rewritten. */
export default function TagList({ tags }: { tags: readonly DocumentTag[] }) {
  if (tags.length === 0) return null;
  const rest = tags.slice(INLINE);
  return (
    <ul className="tag-list" role="list">
      {tags.slice(0, INLINE).map((t) => (
        <li key={t.tag_id}>
          <Tag group={t.group_name} name={t.tag_name} swatch={t.tag_swatch} />
        </li>
      ))}
      {rest.length > 0 ? <TagOverflow tags={rest} /> : null}
    </ul>
  );
}

/** `+n`: opens on hover, focus and tap; a top-layer popover, so a scrolling grid cell never clips it. */
function TagOverflow({ tags }: { tags: readonly DocumentTag[] }) {
  const id = useId();
  const [open, setOpen] = useState(false);
  const item = useRef<HTMLLIElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const popover = useRef<HTMLDivElement>(null);
  const hovered = useRef(false);

  const place = () => {
    if (trigger.current === null || popover.current === null) return;
    // gap 0: the pointer must be able to cross from the button onto the popover (WCAG 1.4.13)
    const { top, left } = placeBelow(
      trigger.current.getBoundingClientRect(),
      popover.current.getBoundingClientRect(),
      0,
      tokenPixels("--space-2"),
      { width: window.innerWidth, height: window.innerHeight },
    );
    popover.current.style.top = `${top}px`;
    popover.current.style.left = `${left}px`;
  };

  useLayoutEffect(() => {
    const el = popover.current;
    if (el === null) return;
    if (open) {
      if (!el.matches(":popover-open")) el.showPopover();
      place();
    } else if (el.matches(":popover-open")) {
      el.hidePopover();
    }
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      event.stopPropagation(); // Esc closes the popover only, the HelpTip rule; focus stays where it was
      setOpen(false);
    };
    const onDown = (event: PointerEvent) => {
      const target = event.target as Node;
      if (!item.current?.contains(target) && !popover.current?.contains(target)) setOpen(false);
    };
    // reposition, never close: focusing the button scrolls its container and must not shut the popover
    window.addEventListener("keydown", onKey, true);
    document.addEventListener("pointerdown", onDown);
    window.addEventListener("scroll", place, true);
    window.addEventListener("resize", place);
    return () => {
      window.removeEventListener("keydown", onKey, true);
      document.removeEventListener("pointerdown", onDown);
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
    };
  }, [open]);

  return (
    <li
      className="tag-more"
      onBlur={(event) => {
        if (!item.current?.contains(event.relatedTarget as Node | null) && !hovered.current) setOpen(false);
      }}
      onFocus={() => setOpen(true)}
      onPointerEnter={(event) => {
        if (event.pointerType === "touch") return;
        hovered.current = true;
        setOpen(true);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType === "touch") return;
        hovered.current = false;
        if (!item.current?.contains(document.activeElement)) setOpen(false);
      }}
      ref={item}
    >
      <button
        aria-controls={id}
        aria-describedby={id}
        aria-expanded={open}
        className="tag-more-button"
        onClick={() => setOpen(true)}
        ref={trigger}
        type="button"
      >
        +{tags.length}
        <span className="visually-hidden"> more tags</span>
      </button>
      <div className="tag-more-popover" id={id} popover="manual" ref={popover}>
        <Surface className="tag-more-body" shadow="md">
          <ul className="tag-more-list" role="list">
            {tags.map((t) => (
              <li key={t.tag_id}>
                <Tag group={t.group_name} name={t.tag_name} swatch={t.tag_swatch} />
              </li>
            ))}
          </ul>
        </Surface>
      </div>
    </li>
  );
}
