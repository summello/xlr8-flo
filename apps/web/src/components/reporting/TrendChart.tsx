import { CheckCircle, Clock, Hourglass, WarningCircle } from "@phosphor-icons/react";
import { useEffect, useId, useState } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { chartUnits, scaled, share } from "../../lib/decimal";
import "../../styles/requisitions.css";
import HelpTip from "../help/HelpTip";
import { failure, label } from "../projects/api";
import ReqField from "../requisitions/ReqField";
import Money from "../ui/Money";
import { filterQuery, type FilterQuery } from "./filters";
import { BUCKETS, GRAINS, PERIODS, bucketDates, bucketLabel, freshness, series, targetQuery, type Bucket, type ChartPeriod, type Grain, type Target, type TimeBucket, type View } from "./model";
import PanelError from "./PanelError";
import { referenceOf } from "../../lib/support";

type Series = components["schemas"]["TimeSeriesRead"];
type Data = { main: Series; whole: Series };
const ROWS = 50;
const icon = { "aria-hidden": true, weight: "regular" } as const;
const TONE_ICONS = { current: <CheckCircle {...icon} />, stale: <Clock {...icon} />, failed: <WarningCircle {...icon} />, never: <Hourglass {...icon} /> };
const strokes = (bucket: Bucket) => ({ stroke: `var(--chart-${series(bucket)})`, strokeDasharray: `var(--chart-${series(bucket)}-stroke)` });
const moved = (bucket: TimeBucket, name: Bucket) => scaled(bucket[name]) !== 0n;

export default function TrendChart({ target, view, title, onView, onDenied, onEmpty, onSettled }: {
  target: Target; view: View; title?: string; onView: (view: View) => void; onDenied?: () => void; onEmpty?: () => void; onSettled: () => void;
}) {
  const id = useId();
  const kind = target.kind, targetId = "id" in target ? target.id : undefined;
  const { grain, period, from, to } = view;
  const [data, setData] = useState<Data | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reference, setReference] = useState<string | null>(null);
  const [fieldError, setFieldError] = useState<string | null>(null);
  const [absent, setAbsent] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [hidden, setHidden] = useState<Set<Bucket>>(() => new Set(["allocated", "reserved", "available"]));
  const [active, setActive] = useState(0);
  const [page, setPage] = useState(0);
  // The form follows the URL (Back), but "Date range" is only a draft until Apply.
  const key = `${period}|${from}|${to}`;
  const fresh = { key, period, from: from ?? "", to: to ?? "" };
  const [form, setForm] = useState(fresh);
  if (form.key !== key) setForm(fresh);

  const filterKey = JSON.stringify(filterQuery(target, view));
  useEffect(() => {
    let live = true;
    const filter = JSON.parse(filterKey) as FilterQuery;
    const query = (value: Grain | "range") => ({ ...targetQuery(kind, targetId), grain: value, period, ...(period === "range" ? { from, to } : {}), ...filter });
    const read = (value: Grain | "range") => kind === "mine"
      ? apiClient.GET("/api/v1/reporting/time-series/mine", { params: { query: query(value) } })
      : apiClient.GET("/api/v1/reporting/time-series", { params: { query: query(value) } });
    void Promise.all([grain, "range" as const].map(read)).then(([main, whole]) => {
      if (!live) return;
      const bad = [main!, whole!].find(result => !result.data);
      setFieldError(null); setError(null); setReference(null); setAbsent(false);
      if (!bad) { setData({ main: main!.data!, whole: whole!.data! }); setActive(0); setPage(0); }
      else if ([403, 404].includes(bad.response.status)) { setData(null); setAbsent(true); if (bad.response.status === 403) onDenied?.(); onEmpty?.(); }
      else {
        const field = bad.error?.errors?.find(item => item.field === "range" || item.field === "period");
        if (field) setFieldError(field.message); else { setError(failure(bad.error, "Loading movement over time")); setReference(referenceOf(bad.error)); }
      }
      onSettled();
    }).catch(() => { if (live) { setError(failure(undefined, "Loading movement over time")); onSettled(); } });
    return () => { live = false; };
  }, [kind, targetId, grain, period, from, to, filterKey, attempt, onDenied, onEmpty, onSettled]);

  if (absent) return null;
  const status = data && freshness(data.main.summary);
  const currency = data?.main.currency ?? null;
  const buckets = status && status.tone !== "never" && currency ? data!.main.buckets : [];
  const shown = BUCKETS.filter(bucket => !hidden.has(bucket));
  const units = buckets.map(bucket => Object.fromEntries(shown.map(name => [name, chartUnits(bucket[name], currency!)])) as Record<Bucket, bigint>);
  const values = units.flatMap(row => shown.map(name => row[name]));
  const low = values.reduce((min, n) => (n < min ? n : min), 0n);
  const span = values.reduce((max, n) => (n > max ? n : max), 0n) - low;
  // Chart geometry only: unitless positions in a 0..100 box, never a displayed figure.
  const x = (i: number) => (i + 0.5) * (100 / buckets.length);
  const y = (n: bigint) => 100 - parseInt(share(n - low, span).replace(".", ""), 10) / 100;
  const current = buckets[Math.min(active, buckets.length - 1)];
  const largest = buckets.filter(bucket => moved(bucket, "actual")).reduce<TimeBucket | null>((best, bucket) => (!best || scaled(bucket.actual) > scaled(best.actual) ? bucket : best), null);
  const any = buckets.some(bucket => BUCKETS.some(name => moved(bucket, name)));
  const last = Math.max(0, Math.ceil(buckets.length / ROWS) - 1);
  const first = Math.min(page, last) * ROWS;
  const total = data?.whole.buckets[0];
  const cells = (bucket: TimeBucket) => BUCKETS.map(name => <td key={name} className="chart-table-value" data-label={label(name)} data-value={bucket[name]} data-currency={currency!}><Money value={bucket[name]} currency={currency!} /></td>);

  return <figure className="dashboard-card reporting-plot" tabIndex={-1} aria-labelledby={`${id}-title`}>
    <figcaption>
      <h2 id={`${id}-title`}>{title ?? "Movement Over Time"}</h2>
      <p id={`${id}-summary`}>{currency && <>{currency}; movements in each period, by effective date. </>}{buckets.length > 0 && (largest ? <>Largest actual movement: {bucketLabel(data!.main.grain, largest)}, <Money value={largest.actual} currency={currency!} />.</> : any ? "No actual movements in this period." : "No movements in this period.")}</p>
      {kind === "project" && <p>This project's own movements. Sub-projects are listed below and reported on their own pages.</p>}
    </figcaption>
    <form className="reporting-controls" noValidate onSubmit={e => {
      e.preventDefault();
      const next: View = { ...view, period: "range", from: form.from, to: form.to };
      if (period === "range" && from === form.from && to === form.to) setAttempt(n => n + 1); else onView(next);
    }}>
      <div><span><label htmlFor={`${id}-grain`}>Grain</label><HelpTip term="report_grain" /></span>
        <select id={`${id}-grain`} value={grain} onChange={e => onView({ ...view, grain: e.target.value as Grain })}>{Object.entries(GRAINS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></div>
      <div><span><label htmlFor={`${id}-period`}>Period</label><HelpTip term="report_period" /></span>
        <select id={`${id}-period`} value={form.period} onChange={e => { const next = e.target.value as ChartPeriod; setForm({ ...form, period: next }); if (next !== "range") onView({ ...view, period: next }); }}>{Object.entries(PERIODS).map(([value, text]) => <option key={value} value={value}>{text}</option>)}</select></div>
      {form.period === "range" && <>
        {(["from", "to"] as const).map(name => <ReqField key={name} id={`${id}-${name}`} label={name === "from" ? "From" : "To"} help={name === "from" ? "First day included." : "Last day included."} error={name === "to" ? fieldError ?? undefined : undefined}>
          {props => <input {...props} type="date" value={form[name]} onChange={e => setForm({ ...form, [name]: e.target.value })} />}
        </ReqField>)}
        <button type="submit">Apply</button>
      </>}
    </form>
    {fieldError && form.period !== "range" && <p role="alert">{fieldError}</p>}
    {error && <PanelError message={error} reference={reference} retry={() => setAttempt(n => n + 1)} />}
    {!data && !error && !fieldError && <p className="dashboard-loading" role="status">Loading movement over time…</p>}
    {status && <p className="reporting-freshness" data-tone={status.tone}>{TONE_ICONS[status.tone]} <span>{status.text}</span></p>}
    {data && !currency && status?.tone !== "never" && <p>No budget yet</p>}
    {buckets.length > 0 && current && <>
      <svg role="img" aria-labelledby={`${id}-title`} aria-describedby={`${id}-summary`} className="reporting-trend" width="100%" viewBox="0 0 100 100" preserveAspectRatio="none"
        onPointerMove={e => { const box = e.currentTarget.getBoundingClientRect(); setActive(Math.max(0, Math.min(buckets.length - 1, Math.floor(((e.clientX - box.left) / box.width) * buckets.length)))); }}>
        {[25, 50, 75].map(at => <line key={at} className="reporting-grid" x1="0" x2="100" y1={at} y2={at} />)}
        <line className="reporting-grid" x1="0" x2="100" y1={y(0n)} y2={y(0n)} />
        <line className="reporting-active" x1={x(Math.min(active, buckets.length - 1))} x2={x(Math.min(active, buckets.length - 1))} y1="0" y2="100" />
        {shown.map(name => <polyline key={name} data-series={name} style={strokes(name)} points={units.map((row, i) => `${x(i)},${y(row[name])}`).join(" ")} />)}
      </svg>
      <div className="dashboard-legend" aria-label="Chart legend">{BUCKETS.map(name => <button key={name} type="button" aria-pressed={!hidden.has(name)} onClick={() => setHidden(old => { const next = new Set(old); if (!next.delete(name)) next.add(name); return next; })}>
        <svg className="reporting-swatch" aria-hidden="true" viewBox="0 0 24 8"><line x1="0" x2="24" y1="4" y2="4" style={strokes(name)} /></svg>{name}</button>)}</div>
      <div className="reporting-stepper">
        <button type="button" onClick={() => setActive(n => Math.max(0, n - 1))}>Previous period</button>
        <button type="button" onClick={() => setActive(n => Math.min(buckets.length - 1, n + 1))}>Next period</button>
      </div>
      <p role="status" className="dashboard-tooltip">{bucketLabel(data!.main.grain, current)} · {bucketDates(current)}: {shown.map(name => <span key={name}>{label(name)}: <Money value={current[name]} currency={currency!} /> </span>)}</p>
      <div className="dashboard-plot" role="region" aria-label={title ? `${title}, table` : "Movement over time table"} tabIndex={0}><table className="reporting-table"><caption>Movement over time data</caption>
        <thead><tr><th>Period</th><th>Dates</th>{BUCKETS.map(name => <th key={name}>{label(name)}</th>)}</tr></thead>
        <tbody>{buckets.slice(first, first + ROWS).map(bucket => <tr key={`${bucket.starts_on}-${bucket.ends_on}`}><th scope="row">{bucketLabel(data!.main.grain, bucket)}</th><td data-label="Dates">{bucketDates(bucket)}</td>{cells(bucket)}</tr>)}</tbody>
        {total && <tfoot><tr><th scope="row">{bucketLabel("range", total)}</th><td data-label="Dates">{bucketDates(total)}</td>{cells(total)}</tr></tfoot>}
      </table></div>
      {buckets.length > ROWS && <div className="reporting-stepper">
        <button type="button" onClick={() => setPage(Math.max(0, Math.min(page, last) - 1))}>Previous rows</button>
        <span>Rows {first + 1}–{Math.min(first + ROWS, buckets.length)} of {buckets.length}</span>
        <button type="button" onClick={() => setPage(Math.min(last, page + 1))}>Next rows</button>
      </div>}
      {data!.main.fx.length > 0 && <p>Each period is converted and rounded on its own, so periods may not add up exactly to the whole period.</p>}
    </>}
  </figure>;
}
