import type { components } from "../../api/generated/schema";
import { formatNumber } from "../../lib/format";
import type { StatusTone } from "../status/tones";

export type Graduation = components["schemas"]["GraduationRead"];
export type TriggerRow = components["schemas"]["TriggerRow"];
type Status = TriggerRow["status"];

export const STATUS: Record<Status, { label: string; tone: StatusTone }> = {
  within_limit: { label: "Within limit", tone: "success" },
  watch: { label: "Watch", tone: "neutral" },
  warning: { label: "Warning", tone: "warning" },
  act_now: { label: "Act now", tone: "danger" },
  trigger_met: { label: "Trigger met", tone: "danger" },
  not_measured: { label: "Not measured", tone: "neutral" },
};

/** The API sends the raw count and its unit; only the display is formatted here (UX-007). */
export function formatCurrent(current: string, unit: string | null): string {
  const n = Number(current);
  const short = { maximumFractionDigits: 1 };
  if (unit === "bytes") return n >= 1e9 ? `${formatNumber(n / 1e9, short)} GB` : `${formatNumber(n / 1e6, short)} MB`;
  if (unit === "seconds") return `${formatNumber(n / 3600, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} h`;
  if (unit === "emails") return `${formatNumber(n)} per day`;
  return formatNumber(n);
}
