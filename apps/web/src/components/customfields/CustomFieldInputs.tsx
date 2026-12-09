import { useCallback } from "react";
import { apiClient } from "../../api/client";
import Field from "../form/Field";
import Input from "../form/Input";
import MoneyInput from "../form/MoneyInput";
import Select from "../form/Select";
import type { SummaryError } from "../form/ErrorSummary";
import Picker, { type PickerOption } from "../projects/Picker";
import { customFieldId, options, type FormField } from "./wire";

export type Entries = Record<string, string | string[]>;

/** A reference field's server-searched options by its `validation.target` (XFN-009). */
function useLoader(target: string) {
  return useCallback(async (q: string): Promise<PickerOption[]> => {
    if (target === "vendor") {
      const { data } = await apiClient.GET("/api/v1/vendors", { params: { query: { q, limit: 20 } } });
      if (!data) throw new Error("lookup failed");
      return data.rows.map(r => ({ value: r.id, label: r.trading_name }));
    }
    if (target === "project") {
      const { data } = await apiClient.GET("/api/v1/projects", { params: { query: { q, page_size: 20 } } });
      if (!data) throw new Error("lookup failed");
      return data.rows.map(r => ({ value: r.id, label: `${r.number} ${r.name}` }));
    }
    const { data } = await apiClient.GET("/api/v1/master/{kind}", { params: { path: { kind: target.replace("master:", "") }, query: { q, page_size: 50, active: true } } });
    if (!data) throw new Error("lookup failed");
    return data.rows.map(r => ({ value: r.id, label: `${r.code} ${r.name}` }));
  }, [target]);
}

// The chosen option lives in the form (not here), so a remount after a unit change still shows what is sent.
function Reference({ field, chosen, onChange }: { field: FormField; chosen: PickerOption[]; onChange: (next: PickerOption[]) => void }) {
  const load = useLoader(String(field.validation.target));
  return <Picker load={load} selected={chosen} max={1} noun="records" onChange={onChange} />;
}

export default function CustomFieldInputs({ fields, entries, chosen, errors, base, onChange, onChoose }: {
  fields: FormField[];
  entries: Entries;
  chosen: Record<string, PickerOption[]>;
  errors: readonly SummaryError[];
  base: string | null;
  onChange: (key: string, value: string | string[]) => void;
  onChoose: (key: string, next: PickerOption[]) => void;
}) {
  return <>{fields.filter(f => f.editable || f.computed).map(field => {
    const id = customFieldId(field.key);
    const value = entries[field.key] ?? (field.field_type === "multi_select" ? [] : "");
    const text = typeof value === "string" ? value : "";
    const set = (v: string | string[]) => onChange(field.key, v);
    const open = options(field).filter(o => !o.retired);
    const help = field.computed ? `${field.help_text} Calculated by a rule when the project is saved.` : field.help_text;
    const control = field.computed
      ? <Input autoComplete="off" inputMode="text" disabled value="" readOnly />
      : field.field_type === "money" ? <MoneyInput autoComplete="off" currency={(field.validation.currency as string | undefined) ?? base ?? "—"} value={text} onChange={e => set(e.target.value)} />
      : field.field_type === "boolean" ? <Select value={text} onChange={e => set(e.target.value)}><option value="">Not set</option><option value="true">Yes</option><option value="false">No</option></Select>
      : field.field_type === "single_select" ? <Select value={text} onChange={e => set(e.target.value)}><option value="">Not set</option>{open.map(o => <option key={o.code} value={o.code}>{o.label}</option>)}</Select>
      : field.field_type === "multi_select" ? <Select multiple value={Array.isArray(value) ? value : []} onChange={e => set(Array.from(e.target.selectedOptions, o => o.value))}>{open.map(o => <option key={o.code} value={o.code}>{o.label}</option>)}</Select>
      : field.field_type === "reference" ? <Reference field={field} chosen={chosen[field.key] ?? []} onChange={next => onChoose(field.key, next)} />
      : <Input autoComplete="off" inputMode={field.field_type === "number" ? "decimal" : "text"}
        type={field.field_type === "date" ? "date" : field.field_type === "datetime" ? "datetime-local" : "text"}
        maxLength={field.field_type === "text" ? Number(field.validation.max_length ?? 200) : undefined}
        value={text} onChange={e => set(e.target.value)} />;
    return <Field key={field.key} id={id} label={field.label} help={help} required={field.required && !field.computed} error={errors.find(e => e.fieldId === id)?.message}>{control}</Field>;
  })}</>;
}
