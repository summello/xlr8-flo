import { useEffect, useState } from "react";
import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import { formatDate, formatDateTime, formatNumber } from "../../lib/format";
import KeyValue from "../help/KeyValue";
import { failure, label } from "../projects/api";
import Money from "../ui/Money";
import type { FilterQuery } from "./filters";
import { BUCKETS, PERIODS, basisKind, targetQuery, type Target } from "./model";
import PanelError from "./PanelError";
import { referenceOf } from "../../lib/support";

type Definition = components["schemas"]["KpiDefinitionRead"];
type Card = { definition: Definition; value: components["schemas"]["KpiValueRead"] };

const rank = (code: string) => { const i = BUCKETS.findIndex(bucket => code === `budget.${bucket}`); return i < 0 ? BUCKETS.length : i; };

export default function KpiRow({ target, audience = "executive", label: name = "Key figures", filters, onDenied, onEmpty, onSettled }: {
  target: Target; audience?: "executive" | "operational"; label?: string; filters?: FilterQuery; onDenied?: () => void; onEmpty?: () => void; onSettled: () => void;
}) {
  const kind = target.kind, id = "id" in target ? target.id : undefined;
  const [cards, setCards] = useState<Card[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [reference, setReference] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);
  const filterKey = JSON.stringify(filters ?? {});
  useEffect(() => {
    let live = true;
    const filter = JSON.parse(filterKey) as FilterQuery;
    // G2: a 403 or 404 leaves the figure out; only other failures are errors.
    const load = async () => {
      const definitions = await apiClient.GET("/api/v1/reporting/kpis/", { params: { query: { audience } } });
      if (!definitions.data) {
        const status = definitions.response.status;
        if (status === 403 || status === 404) return { cards: [], problem: null, denied: status === 403 };
        return { cards: null, problem: failure(definitions.error, "Loading key figures"), reference: referenceOf(definitions.error), denied: false };
      }
      const ordered = [...definitions.data].sort((a, b) => rank(a.code) - rank(b.code));
      const values = await Promise.allSettled(ordered.map(({ code }) => kind === "mine"
        ? apiClient.GET("/api/v1/reporting/kpis/{code}/mine", { params: { path: { code }, query: { period: "life", ...filter } } })
        : apiClient.GET("/api/v1/reporting/kpis/{code}/values", { params: { path: { code }, query: { ...targetQuery(kind, id), period: "life", ...filter } } })));
      let problem: string | null = null, reference: string | null = null;
      const shown: Card[] = [];
      values.forEach((result, i) => {
        if (result.status === "rejected") problem = failure(undefined, "Loading key figures");
        else if (result.value.data) shown.push({ definition: ordered[i]!, value: result.value.data });
        else if (![403, 404].includes(result.value.response.status)) { problem = failure(result.value.error, "Loading key figures"); reference = referenceOf(result.value.error); }
      });
      return { cards: shown, problem, reference, denied: false };
    };
    void load().catch(() => ({ cards: null, problem: failure(undefined, "Loading key figures"), denied: false })).then(result => {
      if (!live) return;
      setCards(result.cards); setError(result.problem); setReference("reference" in result ? result.reference ?? null : null);
      if (result.denied) onDenied?.();
      if (!result.problem && !result.cards?.length) onEmpty?.();
      onSettled();
    });
    return () => { live = false; };
  }, [kind, id, audience, filterKey, attempt, onDenied, onEmpty, onSettled]);

  if (!cards && !error) return <div className="dashboard-kpis" data-count={6} aria-hidden="true">{Array.from({ length: 6 }, (_, i) => <div className="dashboard-kpi-skeleton" key={i} />)}</div>;
  if (!error && !cards?.length) return null;
  const rates = new Map((cards ?? []).flatMap(({ value }) => value.fx.map(fx => [fx.from_currency, { ...fx, to: value.currency }] as const)));
  return <section aria-label={name} tabIndex={-1}>
    {error && <PanelError message={error} reference={reference} retry={() => setAttempt(n => n + 1)} />}
    {!!cards?.length && <>
      <div className="dashboard-kpis" data-count={cards.length}>{cards.map(({ definition, value }) => <div className="dashboard-kpi-card" key={definition.code}><div className="dashboard-kpi">
        <span className="dashboard-kpi-label">{definition.name}</span>
        <strong>{value.value === null || (definition.unit === "money" && !value.currency) ? "No budget allocated"
          : definition.unit === "money" ? <Money value={value.value} currency={value.currency!} />
          : formatNumber(Number(value.value), { style: "percent", maximumFractionDigits: 1 })}</strong>
        <span>As of {formatDateTime(value.refreshed_at)}</span>
      </div></div>)}</div>
      {[...rates.values()].map(fx => <p key={fx.from_currency}>{fx.from_currency} amounts converted to {fx.to} at the ECB rate of {formatDate(fx.effective_date)} ({fx.rate}).</p>)}
      <details className="reporting-about"><summary>About these figures</summary>{cards.map(({ definition }) => <section key={definition.code} aria-label={name === "Key figures" ? definition.name : `${definition.name}, ${name}`}><h3>{definition.name}</h3><dl>
        <KeyValue label="Definition" help={null}>{definition.definition}</KeyValue>
        <KeyValue label="Calculation" help={null}>{definition.calculation}</KeyValue>
        <KeyValue label="Source" help={null}>{definition.source}</KeyValue>
        <KeyValue label="Currency basis" help={null}>{definition.currency_basis}</KeyValue>
        <KeyValue label="Refresh" help={null}>{label(definition.refresh)}</KeyValue>
        <KeyValue label="Time basis" help={null}>{definition.time_basis[basisKind(kind)]?.map(period => period === "life" ? "Life to date" : PERIODS[period]).join(", ")}</KeyValue>
      </dl></section>)}</details>
    </>}
  </section>;
}
