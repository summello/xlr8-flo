import { useCallback, useEffect, useState } from "react";
import { apiClient } from "../../api/client";
import KeyValue from "../help/KeyValue";
import Money from "../ui/Money";
import { options, type FormField } from "./wire";
import ErrorReference from "../ui/ErrorReference";

function shown(field: FormField) {
  const value = field.value;
  if (value === null || value === undefined || (Array.isArray(value) && !value.length)) return "—";
  const label = (code: unknown) => options(field).find(o => o.code === code)?.label ?? String(code);
  switch (field.field_type) {
    case "money": {
      const money = value as { amount: string; currency: string };
      return <Money value={money.amount} currency={money.currency} zero="value" />;
    }
    case "number": return <span className="numeric">{String(value)}</span>;
    case "boolean": return value ? "Yes" : "No";
    case "single_select": return label(value);
    case "multi_select": return (value as string[]).map(label).join(", ");
    default: return String(value);
  }
}

/** The project's custom fields the reader may see; a sensitive value is never in the response. */
export default function CustomFieldFacts({ id }: { id: string }) {
  const [fields, setFields] = useState<FormField[] | null>(null);
  const [failed, setFailed] = useState(false);
  const load = useCallback(async () => {
    try {
      const { data } = await apiClient.GET("/api/v1/projects/{id}/custom-fields", { params: { path: { id } } });
      setFailed(!data); if (data) setFields(data);
    } catch { setFailed(true); }
  }, [id]);
  // load updates state only after the network responds; this effect starts the request.
  // eslint-disable-next-line react-hooks/set-state-in-effect
  useEffect(() => { void load(); }, [load]);
  if (failed) return <div role="alert"><p>Custom fields could not load. The rest of the project is shown; retry.</p><button type="button" onClick={() => void load()}>Retry custom fields</button><ErrorReference /></div>;
  if (fields === null) return <p role="status">Loading custom fields…</p>;
  if (!fields.length) return null;
  return <>
    <h2>Custom fields</h2>
    <dl className="project-facts">
      {fields.map(field => <KeyValue key={field.key} label={field.label} help={null}>
        {field.masked ? <span className="req-sub">Restricted. This sensitive value is not shown.</span> : shown(field)}
        <p className="field-help">{field.help_text}</p>
      </KeyValue>)}
    </dl>
  </>;
}
