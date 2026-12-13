import { formatDateTime, formatNumber } from "../../lib/format";
import type { Graduation } from "./model";

export default function GraduationCards({ data }: { data: Graduation }) {
  const asOf = `As of ${formatDateTime(data.generated_at)}`;
  const figure = ({ current, target }: { current: number | null; target: number }) =>
    current === null ? "Not measured" : `${formatNumber(current)} of ${formatNumber(target)}`;
  const cards = [
    { label: "Paying customers", value: figure(data.customers), note: data.customers.reason },
    { label: "Monthly active users", value: figure(data.mau), note: data.mau.reason ?? `Rolling ${data.mau.window_days} days` },
    { label: "Triggers needing action", value: formatNumber(data.summary.needing_action), note: null },
  ];
  return (
    <div className="grad-cards">
      {cards.map(card => (
        <section aria-label={card.label} className="grad-card" key={card.label}>
          <h2 className="grad-card-label">{card.label}</h2>
          <p className="grad-card-value">{card.value}</p>
          {card.note && <p className="grad-note">{card.note}</p>}
          <p className="grad-note">{asOf}</p>
        </section>
      ))}
    </div>
  );
}
