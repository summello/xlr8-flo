import Signal from "../ui/Signal";
import type { Graduation } from "./model";

/** One region, only at Warning or worse; the words and the icon carry the meaning (A11Y-004). */
export default function GraduationSummary({ summary }: { summary: Graduation["summary"] }) {
  const n = summary.needing_action;
  if (n === 0) return null;
  const met = summary.worst_step === 100;
  const tone = met ? "danger" : "warning";
  const count = n === 1 ? "1 graduation trigger needs attention." : `${n} graduation triggers need attention.`;
  return (
    <section aria-label="Triggers needing attention" className={`grad-summary is-${tone}`}>
      <Signal label={met ? "A graduation trigger has been met." : count} tone={tone} why={met && <p className="sig-why">{count}</p>} />
    </section>
  );
}
