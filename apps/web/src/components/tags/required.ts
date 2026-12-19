import type { components } from "../../api/generated/schema";
import { TAG_NOUN, type TagDocumentType } from "./types";

const HIDDEN = "A required label you cannot see is missing. Ask an administrator.";

/** The submit guard's 422 (E24-S07), or null for any other problem. */
export function requiredTagErrors(problem: unknown, documentType: TagDocumentType) {
  const p = problem as components["schemas"]["ProblemDetails"] | null | undefined;
  if (p?.checks?.problem !== "required_tags_missing") return null;
  const errors = p.errors ?? [];
  return {
    summary: `This ${TAG_NOUN[documentType][0]} cannot be submitted yet.`,
    groups: new Map(errors.filter(e => e.field.startsWith("tags.")).map(e => [e.field.slice("tags.".length), e.message])),
    hidden: errors.some(e => e.field === "tags") ? HIDDEN : null,
  };
}

/** To `Edit Tags`, or the card's heading when the person cannot edit. */
export function focusTags() {
  const target = document.getElementById("tags-edit") ?? document.getElementById("tags-card-title");
  target?.scrollIntoView?.({ block: "center" });
  target?.focus();
}
