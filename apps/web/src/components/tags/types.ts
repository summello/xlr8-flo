import type { components } from "../../api/generated/schema";

export type TagOptions = components["schemas"]["DocumentTagOptions"];
export type TagOptionGroup = components["schemas"]["TagOptionGroup"];

export const TAG_TYPE = { project: "project", requisition: "requisition", vendor: "vendor", rfq: "rfq", purchase_order: "purchase_order" } as const;
export type TagDocumentType = keyof typeof TAG_TYPE;

/** [singular, plural] as the interface writes them. */
export const TAG_NOUN: Record<TagDocumentType, readonly [string, string]> = {
  project: ["project", "projects"],
  requisition: ["requisition", "requisitions"],
  vendor: ["vendor", "vendors"],
  rfq: ["RFQ", "RFQs"],
  purchase_order: ["purchase order", "purchase orders"],
};

export const howMany = (group: TagOptionGroup) => (group.selection === "single" ? "Choose one" : "Choose any");
/** Before submission only: after it the server keeps a required group filled. */
export const requiredWords = (group: TagOptionGroup) => `Required: ${howMany(group).toLowerCase()}`;
