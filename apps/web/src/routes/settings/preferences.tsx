import { LockSimple, WarningCircle } from "@phosphor-icons/react";
import { Fragment, useEffect, useMemo, useRef, useState } from "react";

import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import KeyValue from "../../components/help/KeyValue";
import HelpTip from "../../components/help/HelpTip";
import { writeHeaders } from "../../features/auth/api";
import SignInMethods from "../../features/auth/SignInMethods";
import TrialCard from "../../components/trial/TrialCard";
import { LOCALES, localeLabel } from "../../lib/locales";
import { useReadOnly } from "../../lib/read-only";
import { registerGuard } from "../../lib/navigation-guard";
import { setFormatPreferences } from "../../lib/preferences";
import { setThemePreference, type ThemePreference } from "../../lib/theme";
import ErrorReference from "../../components/ui/ErrorReference";
import "../../styles/projects.css";

type Row = components["schemas"]["PreferenceRead"];
type Display = { theme: ThemePreference; locale: string | null; timeZone: string | null };
type Failure = { id: string; label: string; message: string };

const THEMES: [ThemePreference, string][] = [["light", "Light"], ["dark", "Dark"], ["system", "Match System"]];
const ZONES = (() => {
  try { return Intl.supportedValuesOf("timeZone"); } catch { return ["UTC"]; }
})();
const DEFAULT_ZONE = "Browser Default";
const count = (n: number) => `${n} unsaved ${n === 1 ? "change" : "changes"}`;

/** Page-local Intl: a preview must never reformat the whole app before Save. A bad tag or zone falls back to the browser's. */
function preview(locale: string | null, zone: string | null) {
  const make = <T,>(build: (l: string | undefined, z: string | undefined) => T) => {
    try { return build(locale ?? undefined, zone ?? undefined); } catch { return build(undefined, undefined); }
  };
  const date = make((l, z) => new Intl.DateTimeFormat(l, { dateStyle: "medium", timeStyle: "short", timeZone: z }).format(new Date()));
  const parts = make((l) => new Intl.NumberFormat(l, { minimumFractionDigits: 2, maximumFractionDigits: 2 }).formatToParts(1234567.89));
  return { date, parts };
}

export default function PreferencesPage() {
  const readOnly = useReadOnly(); // TEN-007: saved values as text, nothing to type into
  const [saved, setSaved] = useState<Display | null>(null);
  const [pending, setPending] = useState<Display | null>(null);
  // What is typed in the Time Zone box; only a value from the list (or empty / Browser Default) reaches `pending`.
  const [zoneText, setZoneText] = useState("");
  const etag = useRef<string | null>(null);
  const [rows, setRows] = useState<Row[] | null>(null);
  const [edits, setEdits] = useState<Record<string, { in_app: boolean; email: boolean }>>({});
  const [organization, setOrganization] = useState<components["schemas"]["OrganizationStatus"] | null>(null);
  const [failed, setFailed] = useState(false);
  const [retry, setRetry] = useState(0);
  const [displayStatus, setDisplayStatus] = useState("");
  const [displayErrors, setDisplayErrors] = useState<Failure[]>([]);
  const [notifyStatus, setNotifyStatus] = useState("");
  // The Save button disables while it saves, which drops focus to the body: the result line takes it (2.4.3, A11Y-007).
  const displayLine = useRef<HTMLSpanElement>(null), notifyLine = useRef<HTMLSpanElement>(null);
  useEffect(() => { if (displayStatus === "Saved.") displayLine.current?.focus(); }, [displayStatus]);
  useEffect(() => { if (notifyStatus === "Saved.") notifyLine.current?.focus(); }, [notifyStatus]);
  const [notifyErrors, setNotifyErrors] = useState<Failure[]>([]);
  const [busy, setBusy] = useState<"" | "display" | "notify">("");
  const displayHeading = useRef<HTMLHeadingElement>(null);
  const notifyHeading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    let active = true;
    void Promise.all([apiClient.GET("/api/v1/auth/me"), apiClient.GET("/api/v1/me/notification-preferences")])
      .then(([me, prefs]) => {
        if (!active) return;
        if (!me.data || !prefs.data) return setFailed(true);
        const display = { theme: me.data.theme, locale: me.data.locale, timeZone: me.data.time_zone };
        etag.current = me.response.headers.get("ETag");
        setSaved(display);
        setOrganization(me.data.organization);
        setZoneText(display.timeZone ?? DEFAULT_ZONE);
        setPending(display);
        setRows(prefs.data.items);
        setFailed(false);
      })
      .catch(() => { if (active) setFailed(true); });
    return () => { active = false; };
  }, [retry]);

  // The deep link from the notification inbox lands on the card heading.
  useEffect(() => {
    if (rows && window.location.hash === "#notifications") {
      notifyHeading.current?.scrollIntoView();
      notifyHeading.current?.focus();
    }
  }, [rows]);

  const changedDisplay = useMemo(
    () => (saved && pending ? (Object.keys(saved) as (keyof Display)[]).filter((k) => saved[k] !== pending[k]) : []),
    [saved, pending],
  );
  const changedRows = useMemo(
    () => (rows ?? []).filter((r) => !r.locked && edits[r.event] && (edits[r.event]!.in_app !== r.in_app || edits[r.event]!.email !== r.email)),
    [rows, edits],
  );
  const dirty = changedDisplay.length + changedRows.length > 0;
  useEffect(() => (dirty ? registerGuard(() => true) : undefined), [dirty]);

  if (failed) {
    return (
      <div className="preferences-failed" role="alert">
        <p>Your preferences could not be loaded. Nothing was changed. Try again.</p>
        <button onClick={() => { setFailed(false); setRetry((n) => n + 1); }} type="button">Try Again</button>
      <ErrorReference /></div>
    );
  }
  if (!saved || !pending || !rows) return <p role="status">Loading your preferences…</p>;

  async function saveDisplay() {
    if (!saved || !pending) return;
    setDisplayStatus("");
    if (zoneInvalid) {
      setDisplayErrors([{ id: "pref-time_zone", label: "Time Zone", message: "Choose a time zone from the list, or Browser Default." }]);
      return;
    }
    setBusy("display");
    setDisplayErrors([]);
    const body: components["schemas"]["ProfileUpdate"] = {};
    if (pending.theme !== saved.theme) body.theme = pending.theme;
    if (pending.locale !== saved.locale) body.locale = pending.locale;
    if (pending.timeZone !== saved.timeZone) body.time_zone = pending.timeZone;
    try {
      const { data, response, error } = await apiClient.PATCH("/api/v1/auth/me", {
        body,
        headers: { ...writeHeaders(), ...(etag.current ? { "If-Match": etag.current } : {}) },
      });
      if (data) {
        const next = { theme: data.theme, locale: data.locale, timeZone: data.time_zone };
        etag.current = response.headers.get("ETag") ?? etag.current;
        setSaved(next);
        setThemePreference(next.theme);
        setFormatPreferences({ locale: next.locale, timeZone: next.timeZone });
        setDisplayStatus("Saved.");
      } else if (response.status === 409) {
        // No automatic retry: take the new ETag, keep the person's values, let them decide.
        const fresh = await apiClient.GET("/api/v1/auth/me");
        etag.current = fresh.response.headers.get("ETag") ?? etag.current;
        setDisplayErrors([{ id: "display", label: "Your Profile", message: "Your profile changed in another tab. Your choices are still here — review and save again." }]);
      } else if (response.status === 422) {
        setDisplayErrors((error?.errors ?? []).map((e) => {
          const key = e.field.split(".").pop() ?? "";
          return { id: `pref-${key}`, label: key === "time_zone" ? "Time Zone" : key === "locale" ? "Language and Region" : "Theme", message: e.message };
        }));
      } else {
        setDisplayErrors([{ id: "display", label: "Display", message: "Your choices were not saved. Nothing was changed. Try again." }]);
      }
    } catch {
      setDisplayErrors([{ id: "display", label: "Display", message: "Check your connection and try again. Your choices are still here." }]);
    } finally {
      setBusy("");
    }
  }

  async function saveNotifications() {
    setBusy("notify");
    setNotifyStatus("");
    setNotifyErrors([]);
    const failures: Failure[] = [];
    let done = 0;
    const total = changedRows.length;
    for (const row of changedRows) {
      const want = edits[row.event]!;
      try {
        const { data } = await apiClient.PUT("/api/v1/me/notification-preferences/{event}", {
          params: { path: { event: row.event } },
          body: { in_app: want.in_app, email: want.email },
          headers: writeHeaders(),
        });
        if (!data) throw new Error("refused");
        done += 1;
        setRows((all) => all && all.map((r) => (r.event === row.event ? data : r)));
        setEdits((e) => Object.fromEntries(Object.entries(e).filter(([k]) => k !== row.event)));
      } catch {
        failures.push({ id: `notify-${row.event}`, label: row.label, message: `${row.label} was not saved — try again.` });
      }
    }
    setBusy("");
    if (failures.length === 0) setNotifyStatus("Saved.");
    else {
      setNotifyErrors(failures);
      setNotifyStatus(`${done} of ${total} saved.`);
    }
  }

  const { date, parts } = preview(pending.locale, pending.timeZone);
  const storedLocale = saved.locale && !(LOCALES as readonly string[]).includes(saved.locale) ? saved.locale : null;
  const storedZone = saved.timeZone && !ZONES.includes(saved.timeZone) ? saved.timeZone : null;
  const zoneInvalid = zoneText !== "" && zoneText !== DEFAULT_ZONE && !ZONES.includes(zoneText) && zoneText !== saved.timeZone;
  const fieldError = (id: string) => displayErrors.find((e) => e.id === id);
  const groups = [...new Set(rows.map((r) => r.category))];
  const view = (r: Row) => edits[r.event] ?? { in_app: r.in_app, email: r.email };
  const summary = (errors: Failure[], status: string, id: string) => errors.length > 0 && (
    <section aria-labelledby={id} className="error-summary" role="alert" tabIndex={-1}>
      <h3 id={id}><WarningCircle aria-hidden="true" weight="regular" /> {status || "Not saved"}</h3>
      <ul>{errors.map((e) => <li key={e.id}>{e.id.startsWith("pref-") ? <a href={`#${e.id}`} onClick={(ev) => { ev.preventDefault(); document.getElementById(e.id)?.focus(); }}>{e.label}: {e.message}</a> : e.message}</li>)}</ul>
    </section>
  );

  return (
    <div className="preferences">
      {organization && <TrialCard organization={organization} />}
      <section aria-labelledby="display-heading" className="preferences-card" id="display">
        <h2 id="display-heading" ref={displayHeading} tabIndex={-1}>Display</h2>
        {summary(displayErrors, "Your choices were not saved", "display-summary")}
        {readOnly ? <dl className="project-facts">
          <KeyValue label="Theme" help="pref_theme">{THEMES.find(([value]) => value === saved.theme)?.[1]}</KeyValue>
          <KeyValue label="Language and Region" help="pref_locale">{saved.locale ? localeLabel(saved.locale) : "Browser Default"}</KeyValue>
          <KeyValue label="Time Zone" help="pref_time_zone">{saved.timeZone ?? DEFAULT_ZONE}</KeyValue>
        </dl> : <>
        <fieldset aria-describedby={fieldError("pref-theme") ? "pref-theme-error" : undefined} aria-invalid={fieldError("pref-theme") ? true : undefined} className="form-field" data-invalid={fieldError("pref-theme") ? "true" : undefined} id="pref-theme" tabIndex={-1}>
          <legend>Theme <HelpTip term="pref_theme" /></legend>
          {THEMES.map(([value, label]) => (
            <label key={value} className="preferences-choice">
              <input checked={pending.theme === value} name="theme" onChange={() => setPending({ ...pending, theme: value })} type="radio" value={value} /> {label}
            </label>
          ))}
        </fieldset>
        {fieldError("pref-theme") && <p className="field-error" id="pref-theme-error">{fieldError("pref-theme")!.message}</p>}
        <div className="form-field" data-invalid={fieldError("pref-locale") ? "true" : undefined}>
          <label htmlFor="pref-locale">Language and Region <HelpTip term="pref_locale" /></label>
          <select aria-describedby={fieldError("pref-locale") ? "pref-locale-error" : undefined} aria-invalid={fieldError("pref-locale") ? true : undefined} id="pref-locale" onChange={(e) => setPending({ ...pending, locale: e.target.value || null })} value={pending.locale ?? ""}>
            <option value="">Browser Default</option>
            {storedLocale && <option value={storedLocale}>{localeLabel(storedLocale)} (current)</option>}
            {LOCALES.map((tag) => <option key={tag} value={tag}>{localeLabel(tag)}</option>)}
          </select>
          {fieldError("pref-locale") && <p className="field-error" id="pref-locale-error">{fieldError("pref-locale")!.message}</p>}
        </div>
        <div className="form-field" data-invalid={fieldError("pref-time_zone") ? "true" : undefined}>
          <label htmlFor="pref-time_zone">Time Zone <HelpTip term="pref_time_zone" /></label>
          <input
            aria-describedby={fieldError("pref-time_zone") || zoneInvalid ? "pref-time_zone-error" : undefined}
            aria-invalid={fieldError("pref-time_zone") || zoneInvalid ? true : undefined}
            autoComplete="off"
            id="pref-time_zone"
            list="pref-time_zone-list"
            onChange={(e) => {
              const text = e.target.value;
              setZoneText(text);
              if (text === "" || text === DEFAULT_ZONE) setPending({ ...pending, timeZone: null });
              else if (ZONES.includes(text) || text === saved.timeZone) setPending({ ...pending, timeZone: text });
            }}
            placeholder={DEFAULT_ZONE}
            value={zoneText}
          />
          <datalist id="pref-time_zone-list">
            <option value={DEFAULT_ZONE} />
            {storedZone && <option label={`${storedZone} (current)`} value={storedZone} />}
            {ZONES.map((zone) => <option key={zone} value={zone} />)}
          </datalist>
          {(fieldError("pref-time_zone") || zoneInvalid) && <p className="field-error" id="pref-time_zone-error">{fieldError("pref-time_zone")?.message ?? "Choose a time zone from the list, or Browser Default."}</p>}
        </div>
        </>}
        <p>Dates will look like {date}</p>
        <p>Amounts will look like{" "}
          <span className="preferences-amount">
            {parts.map((p, i) => <span key={i} data-part={p.type === "decimal" || p.type === "fraction" ? "light" : "strong"}>{p.value}</span>)}
          </span>
        </p>
        {!readOnly && <div className="preferences-actions">
          <button disabled={busy !== "" || changedDisplay.length === 0} onClick={() => void saveDisplay()} type="button">Save Display</button>
          <span role="status" tabIndex={-1} ref={displayLine}>{changedDisplay.length > 0 ? count(changedDisplay.length) : displayStatus}</span>
        </div>}
      </section>

      <section aria-labelledby="notifications-heading" className="preferences-card" id="notifications">
        <h2 id="notifications-heading" ref={notifyHeading} tabIndex={-1}>Notifications <HelpTip term="pref_notifications" /></h2>
        <p className="field-help">{!readOnly && "Choose where each update reaches you. "}Security notices are always on.</p>
        {summary(notifyErrors, notifyStatus, "notifications-summary")}
        <table>
          <thead><tr><th scope="col">Event</th><th scope="col">In the App</th><th scope="col">Email</th></tr></thead>
          <tbody>
            {groups.map((group) => (
              <Fragment key={group}>
                <tr><th colSpan={3} scope="colgroup">{group}</th></tr>
                {rows.filter((r) => r.category === group).map((r) => (
                  <tr key={r.event}>
                    <th scope="row">
                      {r.label}
                      {r.locked && <> <LockSimple aria-hidden="true" /> <span>Always On</span></>}
                    </th>
                    {(["in_app", "email"] as const).map((channel) => (
                      <td key={channel}>
                        {r.channels_offered.includes(channel) ? readOnly ? (r[channel] ? "On" : "Off") : (
                          <input
                            aria-label={`${r.label}: ${channel === "email" ? "Email" : "In the App"}`}
                            checked={view(r)[channel]}
                            disabled={r.locked}
                            onChange={(e) => setEdits({ ...edits, [r.event]: { ...view(r), [channel]: e.target.checked } })}
                            type="checkbox"
                          />
                        ) : <><span aria-hidden="true">—</span><span className="visually-hidden">Not available</span></>}
                      </td>
                    ))}
                  </tr>
                ))}
              </Fragment>
            ))}
          </tbody>
        </table>
        {!readOnly && <div className="preferences-actions">
          <button disabled={busy !== "" || changedRows.length === 0} onClick={() => void saveNotifications()} type="button">Save Notifications</button>
          <span role="status" tabIndex={-1} ref={notifyLine}>{changedRows.length > 0 ? count(changedRows.length) : notifyErrors.length === 0 ? notifyStatus : ""}</span>
        </div>}
      </section>
      <SignInMethods />
    </div>
  );
}
