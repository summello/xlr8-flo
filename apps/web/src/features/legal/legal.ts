/**
 * P1: drafts written by an agent, not legal advice. Publishing for real is the operator's step:
 * counsel review, fill the four values, set IN_FORCE, and set `signup_terms_version`
 * (apps/api/src/flo/kernel/config.py) to EFFECTIVE_DATE.
 */
export const IN_FORCE: boolean = false;
export const ENTITY_NAME = "";
export const CONTACT_EMAIL = "";
export const GOVERNING_LAW = "";
export const EFFECTIVE_DATE = "";

export const TO_BE_CONFIRMED = "[to be confirmed]";

/** What still blocks publishing: nothing while the pages are drafts, every empty value once in force. */
export function publishProblems(inForce: boolean, values: Record<string, string>): string[] {
  return inForce ? Object.keys(values).filter((name) => values[name]!.trim() === "") : [];
}

export const LEGAL_PATHS: readonly string[] = ["/terms", "/privacy", "/subprocessors"];
