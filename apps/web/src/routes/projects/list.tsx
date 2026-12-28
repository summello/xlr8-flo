import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useReadOnly } from "../../lib/read-only";
import { apiClient } from "../../api/client";
import DataGrid, { type GridPage } from "../../components/grid/DataGrid";
import { gridColumnHelper } from "../../components/grid/config";
import ExpiredCodeBadge from "../../components/codes/ExpiredCodeBadge";
import StatusPill from "../../components/status/StatusPill";
import { options, toWire, type FormField } from "../../components/customfields/wire";
import ProjectPreview from "../../components/projects/Preview";
import Money from "../../components/ui/Money";
import Person from "../../components/ui/Person";
import { failure, label, statuses, type Project, type ProjectStatus } from "../../components/projects/api";
import type { GridQuery } from "../../lib/grid-params";
import { isFieldFilters, type GridViewDefinition } from "../../lib/grid-preferences";
import { formatDate, formatDateTime } from "../../lib/format";
import type { components } from "../../api/generated/schema";
import ErrorReference from "../../components/ui/ErrorReference";
import "../../styles/projects.css";

type Extra = NonNullable<GridViewDefinition["extra"]>;
const helper = gridColumnHelper<Project>();
const sorts = ["number", "name", "status", "created_at"] as const;
type CustomField = components["schemas"]["FieldDefinitionRead"];
type FieldFilter = components["schemas"]["FieldFilter"];
type Json = components["schemas"]["JsonValue"];
type CustomValues = Record<string, Record<string, Json>>;

function CustomValue({ field, values }: { field: CustomField; values: Record<string, Json> | undefined }) {
  const value = values?.[field.key];
  // Not loaded (or failed) is an empty cell; only a loaded row may say there is no value.
  if (value === undefined || value === null) return values ? <span className="visually-hidden">No value</span> : null;
  const named = (code: unknown) => options(field as unknown as FormField).find(o => o.code === code)?.label ?? String(code);
  switch (field.field_type) {
    case "money": { const money = value as { amount: string; currency: string }; return <Money value={money.amount} currency={money.currency} />; }
    case "number": return <span className="numeric">{String(value)}</span>;
    case "date": return <span title={String(value)}>{formatDate(String(value))}</span>;
    case "datetime": return <span title={String(value)}>{formatDateTime(String(value))}</span>;
    case "boolean": return <>{value ? "Yes" : "No"}</>;
    case "single_select": return <>{named(value)}</>;
    case "multi_select": return <>{(value as unknown[]).map(named).join(", ")}</>;
    default: return <>{String(value)}</>;
  }
}

const operators = ["eq", "gte", "lte", "prefix", "contains"] as const;
type Operator = typeof operators[number];
type Draft = { id: string; key: string; op: Operator; value: string; currency: string };

function operatorsFor(type: string | undefined): [Operator, string][] {
  if (type === "text" || type === "single_select") return [["eq", "is"], ["prefix", "starts with"], ["contains", "contains"]];
  if (type === "number" || type === "money" || type === "date" || type === "datetime") return [["eq", "is"], ["gte", "at least"], ["lte", "at most"]];
  return [["eq", "is"]];
}

function drafts(filters: FieldFilter[]): Draft[] {
  return filters.flatMap(filter => operators.filter(op => filter[op] !== undefined && filter[op] !== null).map(op => {
    const raw: unknown = filter[op];
    const money = typeof raw === "object" ? raw as { amount?: string; currency?: string } : null;
    return { id: crypto.randomUUID(), key: filter.key, op, value: String(money ? money.amount ?? "" : raw), currency: money?.currency ?? "" };
  }));
}

/** What the control shows: a stored instant as local `datetime-local` text, a choice as its first option. */
function shown(field: CustomField | undefined, draft: Draft): string {
  if (field?.field_type === "datetime" && /(Z|[+-]\d\d:\d\d)$/i.test(draft.value)) {
    const at = new Date(draft.value);
    return new Date(at.getTime() - at.getTimezoneOffset() * 60_000).toISOString().slice(0, 16);
  }
  if (draft.value === "" && field?.field_type === "boolean") return "true";
  if (draft.value === "" && (field?.field_type === "single_select" || field?.field_type === "multi_select")) {
    return options(field as unknown as FormField)[0]?.code ?? "";
  }
  return draft.value;
}

function toFilter(field: CustomField | undefined, draft: Draft): FieldFilter {
  const text = shown(field, draft);
  const currency = (field?.validation.currency as string | undefined) ?? draft.currency;
  // A multi_select is searched by one option code, not the list a form would send.
  const value = field && field.field_type !== "multi_select" ? toWire(field as unknown as FormField, text, currency) : text;
  return { key: draft.key, [draft.op]: value ?? text };
}

function CustomFilters({ fields, applied, apply }: { fields: CustomField[]; applied: FieldFilter[]; apply: (next: FieldFilter[]) => void }) {
  const filterable = fields.filter(f => f.searchable);
  const signature = JSON.stringify(applied);
  const [seen, setSeen] = useState(signature);
  const [rows, setRows] = useState(() => drafts(applied));
  const [added, setAdded] = useState<string | null>(null);
  const summary = useRef<HTMLElement>(null);
  // A saved view or Back replaced the filters. Adjusted during render so the panel stays open and focus stays put.
  if (seen !== signature) { setSeen(signature); setRows(drafts(applied)); }
  if (!filterable.length && !applied.length) return null;
  const change = (id: string, next: Partial<Draft>) => setRows(current => current.map(r => r.id === id ? { ...r, ...next } : r));
  return <details>
    <summary ref={summary}>Custom field filters ({applied.length})</summary>
    <form onSubmit={e => { e.preventDefault(); apply(rows.map(r => toFilter(fields.find(f => f.key === r.key), r))); }}>
      {rows.map((row, index) => {
        const field = fields.find(f => f.key === row.key);
        const type = field?.field_type;
        const choices = type === "boolean" ? [{ code: "true", label: "Yes" }, { code: "false", label: "No" }]
          : type === "single_select" || type === "multi_select" ? options(field as unknown as FormField) : null;
        const set = (value: string) => change(row.id, { value });
        const name = `Filter ${index + 1}`;
        return <div className="project-actions" role="group" aria-label={name} key={row.id}>
          <label>Field<select aria-label={`${name} field`} autoFocus={row.id === added} value={row.key} onChange={e => change(row.id, { key: e.target.value, op: "eq", value: "", currency: "" })}>
            {!filterable.some(f => f.key === row.key) && <option value={row.key}>{row.key}</option>}
            {filterable.map(f => <option key={f.key} value={f.key}>{f.label}</option>)}
          </select></label>
          <label>Operator<select aria-label={`${name} operator`} value={row.op} onChange={e => change(row.id, { op: e.target.value as Operator })}>
            {operatorsFor(type).map(([op, text]) => <option key={op} value={op}>{text}</option>)}
          </select></label>
          <label>Value{choices
            ? <select aria-label={`${name} value`} value={shown(field, row)} onChange={e => set(e.target.value)}>{choices.map(o => <option key={o.code} value={o.code}>{o.label}</option>)}</select>
            : <input aria-label={`${name} value`} required value={shown(field, row)} onChange={e => set(e.target.value)}
              type={type === "number" ? "number" : type === "date" ? "date" : type === "datetime" ? "datetime-local" : "text"}
              step={type === "number" ? "any" : undefined} inputMode={type === "money" ? "decimal" : undefined} />}</label>
          {type === "money" && (field!.validation.currency
            ? <span>{String(field!.validation.currency)}</span>
            : <label>Currency<input aria-label={`${name} currency`} required maxLength={3} pattern="[A-Z]{3}" value={row.currency} onChange={e => change(row.id, { currency: e.target.value.toUpperCase() })} /></label>)}
          <button type="button" aria-label={`Remove ${name.toLowerCase()}`} onClick={() => { setRows(current => current.filter(r => r.id !== row.id)); summary.current?.focus(); }}>Remove</button>
        </div>;
      })}
      <div className="project-actions">
        <button type="button" disabled={rows.length >= 5 || !filterable.length} onClick={() => {
          const id = crypto.randomUUID();
          setAdded(id);
          setRows(current => [...current, { id, key: filterable[0]!.key, op: "eq", value: "", currency: "" }]);
        }}>Add filter</button>
        <button type="submit">Apply</button>
      </div>
    </form>
  </details>;
}

function readFilters(raw: string | null): FieldFilter[] | undefined {
  try {
    const parsed: unknown = JSON.parse(raw ?? "null");
    return isFieldFilters(parsed) && parsed.length ? parsed : undefined;
  } catch {
    return undefined;
  }
}

function readExtra(): Extra {
  const params = new URLSearchParams(window.location.search);
  const group = params.get("group_by");
  const status = params.get("status");
  const cf = readFilters(params.get("cf"));
  return {
    ...(cf ? { cf } : {}),
    ...(group === "status" || group === "bu" ? { group_by: group } : {}),
    ...(status && statuses.includes(status as ProjectStatus) ? { status } : {}),
    ...(params.get("bu_id") ? { bu_id: params.get("bu_id")! } : {}),
  };
}

export default function ProjectList({ navigate }: { navigate: (href: string) => void }) {
  const readOnly = useReadOnly();
  const [preview, setPreview] = useState<Project | null>(null);
  const [origin, setOrigin] = useState<HTMLElement | null>(null);
  const [extra, setExtra] = useState<Extra>(readExtra);
  const [identity, setIdentity] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [retry, setRetry] = useState(0);
  const [units, setUnits] = useState<{ label: string; value: string }[]>([]);
  const [fields, setFields] = useState<CustomField[]>([]);
  const [values, setValues] = useState<CustomValues>({});
  const [pending, setPending] = useState<readonly string[]>([]);
  const [valuesFailed, setValuesFailed] = useState(false);
  useEffect(() => {
    let active = true;
    void apiClient.GET("/api/v1/auth/me").then(({ data, error }) => {
      if (!active) return;
      if (data) { setIdentity(data.identity_id); setError(null); }
      else setError(failure(error, "Loading your saved views"));
    }).catch(() => { if (active) setError(failure(undefined, "Loading your saved views")); });
    void apiClient.GET("/api/v1/org/units", { params: { query: { page_size: 50 } } }).then(({ data }) => {
      if (active && data) setUnits(data.rows.map(u => ({ label: u.name, value: u.id })));
    }).catch(() => { /* The list stays usable with the existing BU filter. */ });
    void apiClient.GET("/api/v1/projects/custom-field-columns").then(({ data }) => {
      if (active && data) setFields(data);
    }).catch(() => { /* The list stays usable without custom columns. */ });
    return () => { active = false; };
  }, [retry]);
  // Values travel beside the rows (ProjectRead carries none): fetch for loaded ids once there is a column.
  const hasFields = fields.length > 0;
  useEffect(() => {
    if (!hasFields || valuesFailed || !pending.length) return;
    let active = true;
    const ids = pending.slice(0, 50);
    const failed = () => { if (active) setValuesFailed(true); };
    void apiClient.GET("/api/v1/projects/custom-field-values", { params: { query: { ids } } }).then(({ data }) => {
      if (!active) return;
      if (!data) return failed();
      setValues(current => ({ ...current, ...Object.fromEntries(data.rows.map(r => [r.id, r.values])) }));
      setPending(current => current.filter(id => !ids.includes(id)));
    }).catch(failed);
    return () => { active = false; };
  }, [hasFields, pending, valuesFailed]);
  useEffect(() => {
    const pop = () => setExtra(current => {
      const next = readExtra();
      return current.group_by === next.group_by && current.status === next.status && current.bu_id === next.bu_id
        && JSON.stringify(current.cf) === JSON.stringify(next.cf) ? current : next;
    });
    window.addEventListener("popstate", pop);
    return () => window.removeEventListener("popstate", pop);
  }, []);
  const changeExtra = useCallback((next: GridViewDefinition["extra"]) => {
    const value = next ?? {};
    const params = new URLSearchParams(window.location.search);
    for (const key of ["group_by", "status", "bu_id"] as const) {
      if (value[key]) params.set(key, value[key]); else params.delete(key);
    }
    if (value.cf?.length) params.set("cf", JSON.stringify(value.cf)); else params.delete("cf");
    params.delete("cursor");
    window.history.pushState(null, "", `${window.location.pathname}?${params}`);
    setExtra(value);
  }, []);
  const columns = useMemo(() => {
    const groupKey = (row: Project) => extra.group_by === "status" ? row.status : row.bu_id;
    const grouped = (row: Project) => extra.group_by === "status" ? label(row.status) : row.bu_name ?? "Not available";
    return helper.columns([
      ...(extra.group_by ? [helper.display({
        id: "group", header: "Group", meta: { label: "Group", help: "group" }, enableSorting: false,
        cell: ({ row, table }) => {
          const previous = table.getRowModel().rows[row.index - 1]?.original;
          const first = !previous || groupKey(previous) !== groupKey(row.original);
          return first ? <span className="project-group-start"><span className="visually-hidden">Group: </span>{grouped(row.original)}</span> : null;
        },
      })] : []),
      helper.accessor("number", { header: "Number", meta: { label: "Number", help: null }, enableSorting: !extra.group_by }),
      helper.accessor("name", { header: "Name", meta: { label: "Name", help: null }, enableSorting: !extra.group_by,
        cell: ({ row }) => <a href={`/projects/${row.original.id}`} onClick={e => { e.preventDefault(); navigate(`/projects/${row.original.id}`); }}>{row.original.name}</a> }),
      helper.accessor("status", { header: "Status", meta: { label: "Status", help: "status" }, enableSorting: !extra.group_by,
        cell: ({ getValue }) => <StatusPill docType="project" status={getValue() as ProjectStatus} /> }),
      helper.accessor("codes_expired", { header: "Codes", meta: { label: "Codes", help: "codes" }, enableSorting: false,
        cell: ({ getValue }) => getValue() ? <ExpiredCodeBadge /> : <span className="visually-hidden">Codes usable</span> }),
      helper.accessor("bu_name", { header: "BU / OU", meta: { label: "BU / OU", help: "business_unit" }, enableSorting: false, cell: ({ row }) => row.original.bu_name ?? "Not available" }),
      helper.accessor("owner_id", { header: "Owner", meta: { label: "Owner", help: "owner" }, enableSorting: false,
        cell: ({ row }) => row.original.owner_email ? <Person name={row.original.owner_name} email={row.original.owner_email} /> : "Not available" }),
      helper.accessor("health", { header: "Health", meta: { label: "Health", help: "health" }, enableSorting: false, cell: ({ getValue }) => label(getValue()) }),
      helper.accessor("allocated", { header: "Allocated", meta: { label: "Allocated", numeric: true, help: "allocated" }, enableSorting: false,
        cell: ({ row }) => <Money value={row.original.allocated ?? null} currency={row.original.currency} /> }),
      helper.accessor("available", { header: "Available", meta: { label: "Available", numeric: true, help: "available" }, enableSorting: false,
        cell: ({ row }) => <Money value={row.original.available ?? null} currency={row.original.currency} /> }),
      // Display columns: the table caches accessor values per row, and these arrive after the rows.
      ...fields.map(field => helper.display({
        id: `cf.${field.key}`, header: field.label, enableSorting: false,
        meta: { label: field.label, help: null, numeric: field.field_type === "number" || field.field_type === "money" },
        cell: ({ row }) => <CustomValue field={field} values={values[row.original.id]} />,
      })),
    ]);
  }, [extra.group_by, fields, navigate, values]);
  const loadPage = useCallback(async (query: GridQuery, signal: AbortSignal): Promise<GridPage<Project>> => {
    const { data, error } = await apiClient.GET("/api/v1/projects", { signal, params: { query: {
      q: query.filter, sort: query.sort?.id as typeof sorts[number] | undefined,
      direction: query.sort?.direction, cursor: query.cursor ?? undefined, page_size: 50,
      status: extra.status as ProjectStatus | undefined, bu_id: extra.bu_id, group_by: extra.group_by,
      cf: extra.cf?.length ? JSON.stringify(extra.cf) : undefined,
    } } });
    if (!data) throw new Error(failure(error, "Loading projects"));
    setPending(current => [...new Set([...current, ...data.rows.map(r => r.id)])]);
    // ponytail: forward-only cursors cannot prepend or jump to last; add reverse cursors when needed.
    return { rows: data.rows, total: data.total, startIndex: 0, nextCursor: data.next_cursor, previousCursor: null, lastCursor: null };
  }, [extra]);
  return <section className="projects">
    <div className="project-toolbar">{!readOnly && <a className="form-submit" href="/projects/new" onClick={e => { e.preventDefault(); navigate("/projects/new"); }}>Create project</a>}
      <label>Group by<select aria-label="Group by" value={extra.group_by ?? ""} onChange={e => changeExtra({ ...extra, group_by: e.target.value as Extra["group_by"] || undefined })}><option value="">None</option><option value="status">Status</option><option value="bu">Business unit</option></select></label>
      <label>Status filter<select aria-label="Status filter" value={extra.status ?? ""} onChange={e => changeExtra({ ...extra, status: e.target.value || undefined })}><option value="">All statuses</option>{statuses.map(s => <option key={s} value={s}>{label(s)}</option>)}</select></label>
      <label>Business unit filter<select aria-label="Business unit filter" value={extra.bu_id ?? ""} onChange={e => changeExtra({ ...extra, bu_id: e.target.value || undefined })}><option value="">All units</option>{units.map(u => <option key={u.value} value={u.value}>{u.label}</option>)}</select></label>
      <CustomFilters fields={fields} applied={extra.cf ?? []} apply={cf => changeExtra({ ...extra, cf: cf.length ? cf : undefined })} />
    </div>
    <p aria-live="polite">{extra.group_by ? "Sorting is disabled while grouped. Projects are ordered by group, number and id." : "Search, sort and save a personal project view."}</p>
    {error && <div role="alert"><p>{error}</p><button onClick={() => setRetry(n => n + 1)}>Try again</button><ErrorReference /></div>}
    {valuesFailed && <div role="status"><p>Custom field values could not be loaded.</p><button onClick={() => setValuesFailed(false)}>Try again</button></div>}
    {!identity && !error && <p role="status">Loading your project views…</p>}
    {identity && <DataGrid ariaLabel="Projects data grid" columns={columns} endpoint="/api/v1/projects" loadPage={loadPage}
      emptyActionLabel="Add your first project" emptyMessage="No projects match this view." filterLabel="Search projects" filterPlaceholder="Search number or name"
      getRowId={row => row.id} gridId="projects" onEmptyAction={readOnly ? undefined : () => navigate("/projects/new")} onOpenRow={(row, element) => { setOrigin(element); setPreview(row); }}
      recordLabel="projects" sortableColumnIds={sorts} userId={identity} viewExtra={extra} onViewExtra={changeExtra} />}
    <ProjectPreview project={preview} origin={origin} close={() => setPreview(null)} open={id => navigate(`/projects/${id}`)} />
  </section>;
}
