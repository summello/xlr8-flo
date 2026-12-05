import { useEffect, useRef, useState } from "react";

import {
  MAX_QUERY,
  SEARCH_ROUTES,
  searchNotice,
  searchPageHref,
  useRecordSearch,
  type SearchType,
} from "../components/command/useRecordSearch";
import StatusPill, { type StatusPillProps } from "../components/status/StatusPill";

const HEADINGS: Record<SearchType, string> = {
  project: "Projects",
  requisition: "Requisitions",
  rfq: "RFQs",
  purchase_order: "Purchase orders",
  vendor: "Vendors",
};

const pill = (type: SearchType, status: string) => ({ docType: type, status }) as StatusPillProps;

const readQuery = () => new URLSearchParams(window.location.search).get("q") ?? "";

type SearchPageProps = {
  navigate: (href: string) => void;
  /** A new object on every in-app or Back/Forward navigation to this page. */
  visit: object;
};

export default function SearchPage({ navigate, visit }: SearchPageProps) {
  const [query, setQuery] = useState(readQuery);
  const [seen, setSeen] = useState(visit);
  if (seen !== visit) {
    setSeen(visit);
    setQuery(readQuery());
  }
  const input = useRef<HTMLInputElement>(null);
  const arrived = useRef(visit);
  useEffect(() => {
    // Same-path navigation (palette, "See all") does not move focus to main, so take it here.
    if (arrived.current === visit) return;
    arrived.current = visit;
    input.current?.focus();
  }, [visit]);

  const search = useRecordSearch(query, 10);
  const groups = (search.result?.groups ?? []).filter((group) => group.hits.length > 0);
  const found = groups.reduce((total, group) => total + group.hits.length, 0);
  let notice = searchNotice(search);
  if (search.state === "idle") notice = "Type at least 2 characters.";
  if (search.state === "ready" && found === 0) notice = `No records match "${query.trim()}".`;

  return (
    <div className="search-page">
      <form className="search-field" onSubmit={(event) => event.preventDefault()} role="search">
        <label htmlFor="record-search">Search records</label>
        <input
          autoComplete="off"
          id="record-search"
          maxLength={MAX_QUERY}
          onChange={(event) => {
            const next = event.target.value;
            setQuery(next);
            window.history.replaceState(window.history.state, "", next ? searchPageHref(next) : "/search");
          }}
          ref={input}
          type="search"
          value={query}
        />
      </form>
      <p className={notice === null ? "visually-hidden" : undefined} role="status">
        {notice ?? `${found} ${found === 1 ? "result" : "results"}`}
      </p>
      {groups.map(({ type, hits, more }) => (
        <section aria-labelledby={`search-${type}`} key={type}>
          <h2 id={`search-${type}`}>{HEADINGS[type]}</h2>
          <ul>
            {hits.map((hit) => (
              <li key={hit.id}>
                <a
                  className="search-hit"
                  href={SEARCH_ROUTES[type](hit.id)}
                  onClick={(event) => {
                    if (event.metaKey || event.ctrlKey || event.shiftKey) return;
                    event.preventDefault();
                    navigate(SEARCH_ROUTES[type](hit.id));
                  }}
                >
                  <span className="record-number">{hit.number}</span>
                  <span>{hit.label}</span>
                  <StatusPill {...pill(type, hit.status)} />
                </a>
              </li>
            ))}
          </ul>
          {more ? <p>More matches. Refine your search.</p> : null}
        </section>
      ))}
    </div>
  );
}
