import { formatDateTime, formatNumber } from "../../lib/format";
import Signal from "../ui/Signal";
import { formatCurrent, STATUS, type TriggerRow } from "./model";

const COLUMNS = ["Trigger", "Now", "Limit", "Share Used", "Status", "Owner", "Agreed Action", "Cost"] as const;

function Share({ row }: { row: TriggerRow }) {
  if (row.share_percent === null) return <>—</>;
  const share = Number(row.share_percent);
  return (
    <>
      <span aria-hidden="true" className="grad-bar">
        <span className={`grad-fill is-${STATUS[row.status].tone}`} style={{ inlineSize: `${Math.min(share, 100)}%` }} />
      </span>
      <span className="grad-number">{`${formatNumber(share, { maximumFractionDigits: 2 })}%`}</span>
    </>
  );
}

/** The table is the data table for the bars (A11Y-009). Explicit roles: stacking it at 375 px
 *  changes `display`, which would otherwise drop the table semantics in some browsers. */
export default function GraduationTable({ rows }: { rows: TriggerRow[] }) {
  return (
    <table className="grad-table" role="table">
      <caption className="visually-hidden">Each graduation trigger with its current value, limit, share used, status, owner, agreed action and cost.</caption>
      <thead role="rowgroup">
        <tr role="row">
          {COLUMNS.map(name => <th key={name} role="columnheader" scope="col">{name}</th>)}
        </tr>
      </thead>
      <tbody role="rowgroup">
        {rows.map(row => {
          const status = STATUS[row.status];
          const cells = [
            <>
              {row.current === null ? "—" : <span className="grad-number">{formatCurrent(row.current, row.unit)}</span>}
              {row.stale && row.measured_at && <span className="grad-note">{`Last measured ${formatDateTime(row.measured_at)}`}</span>}
            </>,
            row.trigger_text,
            <Share row={row} />,
            <Signal label={status.label} tone={status.tone} why={row.reason && <p className="sig-why">{row.reason}</p>} />,
            row.owner,
            row.action,
            row.cost,
          ];
          return (
            <tr key={row.id} role="row">
              <th data-label={COLUMNS[0]} role="rowheader" scope="row">{row.label}</th>
              {cells.map((cell, i) => (
                <td data-label={COLUMNS[i + 1]} key={COLUMNS[i + 1]} role="cell"><div>{cell}</div></td>
              ))}
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
