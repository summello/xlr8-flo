import * as Dialog from "@radix-ui/react-dialog";
import {
  FileText,
  FolderOpen,
  Gavel,
  MagnifyingGlass,
  ShoppingCart,
  Storefront,
  type Icon,
} from "@phosphor-icons/react";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";

import { restoreFocus } from "../../lib/focus";
import {
  fuzzyMatch,
  permittedCommands,
  searchCommands,
  type Command,
  type CommandGroup,
  type Permission,
  type Phase,
} from "./registry";
import {
  MAX_QUERY,
  MIN_QUERY,
  SEARCH_ROUTES,
  searchNotice,
  searchPageHref,
  useRecordSearch,
  type SearchType,
} from "./useRecordSearch";

type CommandMenuProps = {
  disabledFeatures?: readonly string[];
  onOpenChange: (open: boolean) => void;
  onSelect: (command: Command) => void;
  open: boolean;
  permissions: ReadonlySet<Permission>;
  returnFocusTo: HTMLElement | null;
};

type PaletteCommand = Command & { number?: string };

type CommandSection = {
  commands: PaletteCommand[];
  label: "Recent" | CommandGroup;
};

const GROUPS: readonly CommandGroup[] = ["Actions", "Navigation"];
const SEE_ALL = "record-see-all";

const RECORD_KINDS: Record<SearchType, { icon: Icon; phase: Phase }> = {
  project: { icon: FolderOpen, phase: "plan" },
  requisition: { icon: FileText, phase: "demand" },
  rfq: { icon: Gavel, phase: "commit" },
  purchase_order: { icon: ShoppingCart, phase: "commit" },
  vendor: { icon: Storefront, phase: "commit" },
};

function HighlightedLabel({ label, query }: { label: string; query: string }) {
  const matched = new Set(fuzzyMatch(query, label)?.indices ?? []);
  return (
    <>
      {[...label].map((character, index) =>
        matched.has(index) ? (
          <mark key={`${character}-${index}`}>{character}</mark>
        ) : (
          <Fragment key={`${character}-${index}`}>{character}</Fragment>
        ),
      )}
    </>
  );
}

export default function CommandMenu({
  disabledFeatures,
  onOpenChange,
  onSelect,
  open,
  permissions,
  returnFocusTo,
}: CommandMenuProps) {
  const [query, setQuery] = useState("");
  const [showDestructive, setShowDestructive] = useState(false);
  // By id, not position: record hits arrive above the rows the user may already have moved to.
  const [activeId, setActiveId] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);
  const restoreOnClose = useRef(true);

  const term = query.trim();
  const searching = term.length >= MIN_QUERY;
  const search = useRecordSearch(open ? query : "", 5);
  const notice = searching ? searchNotice(search) : null;

  const localSections = useMemo<CommandSection[]>(() => {
    const visible = searchCommands(permittedCommands(permissions, showDestructive, disabledFeatures), query);
    if (query.trim().length === 0) {
      const recent = visible.filter((command) => command.recent);
      const remaining = visible.filter((command) => !command.recent);
      return [
        { commands: recent, label: "Recent" },
        ...GROUPS.map((group) => ({
          commands: remaining.filter((command) => command.group === group),
          label: group,
        })),
      ].filter((section): section is CommandSection => section.commands.length > 0);
    }
    return GROUPS.map((group) => ({
      commands: visible.filter((command) => command.group === group),
      label: group,
    })).filter((section) => section.commands.length > 0);
  }, [disabledFeatures, permissions, query, showDestructive]);

  const records: PaletteCommand[] = (search.result?.groups ?? []).flatMap(({ type, hits }) =>
    hits.map((hit) => ({
      ...RECORD_KINDS[type],
      group: "Records",
      href: SEARCH_ROUTES[type](hit.id),
      id: `record-${hit.id}`,
      keywords: [],
      label: hit.label,
      number: hit.number,
    })),
  );
  const seeAll: PaletteCommand = {
    group: "Records",
    href: searchPageHref(term),
    icon: MagnifyingGlass,
    id: SEE_ALL,
    keywords: [],
    label: `See all results for "${term}"`,
  };
  const sections: CommandSection[] = searching
    ? [{ commands: [...records, seeAll], label: "Records" }, ...localSections]
    : localSections;

  const results = sections.flatMap((section) => section.commands);
  // Announce a count only when it is true: records searched and settled, or no query at all (4.1.3).
  const counted = term === "" || (searching && search.state !== "loading");
  const count = results.filter((command) => command.id !== SEE_ALL).length;
  // Until the user moves, Enter takes the first real match; "See all" only when nothing else matches.
  const chosen = results.findIndex((command) => command.id === activeId);
  const selectedIndex =
    chosen >= 0 ? chosen : Math.max(results.findIndex((command) => command.id !== SEE_ALL), 0);
  const selectedId = results[selectedIndex]?.id;
  const move = (step: number) =>
    setActiveId(results[(selectedIndex + step + results.length) % results.length]?.id ?? null);

  useEffect(() => {
    if (open && selectedId !== undefined) {
      document.getElementById(`command-${selectedId}`)?.scrollIntoView({ block: "nearest" });
    }
  }, [open, selectedId]);

  useEffect(() => {
    if (!open) return;

    const onModifier = (event: KeyboardEvent) => {
      if (event.key === "Alt") setShowDestructive(event.type === "keydown");
    };
    window.addEventListener("keydown", onModifier);
    window.addEventListener("keyup", onModifier);
    return () => {
      window.removeEventListener("keydown", onModifier);
      window.removeEventListener("keyup", onModifier);
    };
  }, [open]);

  const changeOpen = (nextOpen: boolean) => {
    if (!nextOpen) {
      setActiveId(null);
      setQuery("");
      setShowDestructive(false);
    } else {
      restoreOnClose.current = true;
    }
    onOpenChange(nextOpen);
  };

  const select = (command: Command) => {
    restoreOnClose.current = false;
    changeOpen(false);
    window.setTimeout(() => onSelect(command), 0);
  };

  return (
    <Dialog.Root onOpenChange={changeOpen} open={open}>
      <Dialog.Portal>
        <Dialog.Overlay className="command-overlay" />
        <Dialog.Content
          aria-describedby="command-description"
          className="command-menu glass-command-palette material-shadow"
          data-shadow="xl"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            if (restoreOnClose.current) restoreFocus(returnFocusTo);
          }}
          onOpenAutoFocus={(event) => {
            event.preventDefault();
            restoreOnClose.current = true;
            setActiveId(null);
            setQuery("");
            setShowDestructive(false);
            inputRef.current?.focus();
          }}
        >
          <Dialog.Title className="visually-hidden">Command menu</Dialog.Title>
          <Dialog.Description className="visually-hidden" id="command-description">
            Search permitted records, actions, and navigation destinations.
          </Dialog.Description>
          <label className="command-search">
            <MagnifyingGlass aria-hidden="true" weight="regular" />
            <span className="visually-hidden">Search commands</span>
            <input
              aria-activedescendant={results[selectedIndex] ? `command-${results[selectedIndex].id}` : undefined}
              aria-controls="command-results"
              aria-expanded="true"
              aria-label="Search commands"
              autoComplete="off"
              maxLength={MAX_QUERY}
              onChange={(event) => {
                setQuery(event.target.value);
                setActiveId(null);
              }}
              onKeyDown={(event) => {
                if (event.key === "ArrowDown") {
                  event.preventDefault();
                  move(1);
                } else if (event.key === "ArrowUp") {
                  event.preventDefault();
                  move(-1);
                } else if (event.key === "Enter") {
                  const command = results[selectedIndex];
                  if (command !== undefined) {
                    event.preventDefault();
                    select(command);
                  }
                }
              }}
              placeholder="Find a record or action"
              ref={inputRef}
              role="combobox"
              type="search"
              value={query}
            />
          </label>

          {/* Outside the listbox, which may hold only options (4.1.2). */}
          {notice !== null ? <p className="command-status" role="status">{notice}</p> : null}
          {/* E30-S07: a listbox with nothing to choose is invalid ARIA (4.1.2), so it is one only while it holds options. */}
          <div aria-label={results.length ? "Command results" : undefined} className="command-results" id="command-results" role={results.length ? "listbox" : undefined}>
            {sections.map((section) => (
              <section aria-labelledby={`command-group-${section.label}`} key={section.label} role="group">
                {/* E19-S09: a listbox holds groups of options; a heading or region inside it is invalid ARIA (4.1.2). */}
                <h2 id={`command-group-${section.label}`} role="presentation">{section.label}</h2>
                {section.commands.map((command) => {
                  const index = results.indexOf(command);
                  const Icon = command.icon;
                  return (
                    <button
                      aria-selected={index === selectedIndex}
                      className="command-result"
                      data-phase={command.phase}
                      id={`command-${command.id}`}
                      key={command.id}
                      onClick={() => select(command)}
                      onMouseMove={() => setActiveId(command.id)}
                      role="option"
                      type="button"
                    >
                      <Icon aria-hidden="true" weight="regular" />
                      <span>
                        {command.group === "Records" ? (
                          <>
                            {command.number === undefined ? null : (
                              <span className="record-number">{command.number} </span>
                            )}
                            {command.label}
                          </>
                        ) : (
                          <HighlightedLabel label={command.label} query={query} />
                        )}
                      </span>
                      {command.destructive ? <span className="command-modifier">Alt</span> : null}
                    </button>
                  );
                })}
              </section>
            ))}
            {results.length === 0 ? <p className="command-empty">No permitted commands match.</p> : null}
          </div>
          <p aria-live="polite" className="command-footer">
            {counted ? `${count} ${count === 1 ? "result" : "results"}. ` : null}Hold Alt for destructive commands.
          </p>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
