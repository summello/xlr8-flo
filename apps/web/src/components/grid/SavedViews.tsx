import { FloppyDisk, Trash } from "@phosphor-icons/react";
import { useId, useState, type FormEvent } from "react";

import type { HelpTermId } from "../../help/terms";
import HelpTip from "../help/HelpTip";
import Writable from "../shell/Writable";
import ErrorReference from "../ui/ErrorReference";

type SavedViewsProps<V> = {
  onApply: (view: V) => void;
  /** Resolve `false` to keep the selection. */
  onDelete: (id: string) => void | Promise<boolean>;
  /** Resolve `false` to keep the typed name. */
  onSave: (name: string) => void | Promise<boolean>;
  preserved?: string;
  terms?: { view: HelpTermId; name: HelpTermId };
  views: readonly V[];
};

export default function SavedViews<V extends { id: string; name: string }>({
  onApply,
  onDelete,
  onSave,
  preserved = "Your current grid settings are preserved.",
  terms = { view: "saved_view", name: "view_name" },
  views,
}: SavedViewsProps<V>) {
  const [name, setName] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [error, setError] = useState<string | null>(null);
  const nameId = useId();

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const trimmed = name.trim();
    if (trimmed === "") {
      setError(`Name the view before saving it. ${preserved}`);
      return;
    }
    setError(null);
    if ((await onSave(trimmed)) !== false) setName("");
  };

  return (
    <div className="grid-saved-views">
      <div className="grid-view-picker">
        <label htmlFor={`${nameId}-select`}>Saved view</label>
        <HelpTip term={terms.view} />
        <select
          id={`${nameId}-select`}
          onChange={(event) => {
            const id = event.target.value;
            setSelectedId(id);
            const view = views.find((candidate) => candidate.id === id);
            if (view !== undefined) onApply(view);
          }}
          value={selectedId}
        >
          <option value="">Current settings</option>
          {views.map((view) => (
            <option key={view.id} value={view.id}>
              {view.name}
            </option>
          ))}
        </select>
        <Writable><button
          aria-label="Delete selected personal view"
          className="grid-icon-action"
          disabled={selectedId === ""}
          onClick={async () => {
            if (selectedId === "") return;
            if ((await onDelete(selectedId)) !== false) setSelectedId("");
          }}
          type="button"
        >
          <Trash aria-hidden="true" weight="regular" />
        </button></Writable>
      </div>
      <Writable><form className="grid-view-save" onSubmit={(event) => void submit(event)}>
        <label htmlFor={nameId}>View name</label>
        <HelpTip term={terms.name} />
        <input
          aria-describedby={error === null ? undefined : `${nameId}-error`}
          aria-invalid={error === null ? undefined : true}
          id={nameId}
          onChange={(event) => setName(event.target.value)}
          placeholder="Name this view"
          value={name}
        />
        <button type="submit">
          <FloppyDisk aria-hidden="true" weight="regular" />
          Save view
        </button>
        {error === null ? undefined : (
          <p className="grid-field-error" id={`${nameId}-error`} role="alert">
            {error}
          <ErrorReference /></p>
        )}
      </form></Writable>
    </div>
  );
}
