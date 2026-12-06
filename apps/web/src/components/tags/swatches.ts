import type { components } from "../../api/generated/schema";

export type TagSwatch = components["schemas"]["LabelTagRead"]["swatch"];

// MASTER §2.4 order, frozen by the API's tag_swatch golden vectors.
export const TAG_SWATCHES = [
  "slate", "blue", "azure", "cyan", "teal", "green", "lime",
  "gold", "amber", "orange", "rose", "magenta", "violet", "indigo",
] as const satisfies readonly TagSwatch[];

// Fails tsc when the API grows a swatch this list lacks.
export const swatchesComplete: [Exclude<TagSwatch, (typeof TAG_SWATCHES)[number]>] extends [never] ? true : never = true;

// A document's tags carry the same union (fails tsc if the two schemas drift).
export const documentSwatchMatches: components["schemas"]["DocumentTagRead"]["tag_swatch"] extends TagSwatch
  ? TagSwatch extends components["schemas"]["DocumentTagRead"]["tag_swatch"] ? true : never
  : never = true;

export const swatchLabel = (swatch: TagSwatch) => swatch.charAt(0).toUpperCase() + swatch.slice(1);
