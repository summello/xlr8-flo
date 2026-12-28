import { CircleNotch, Warning } from "@phosphor-icons/react";
import { useCallback, useEffect, useRef, useState } from "react";

import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import KeyValue from "../../components/help/KeyValue";
import { failure, type Problem } from "../../components/requisitions/api";
import ErrorReference from "../../components/ui/ErrorReference";
import { setPageTitle } from "../../lib/page-title";
import { AuthLayout } from "../auth/Screens";
import { ensureCsrf, writeHeaders } from "../auth/api";
import { needsStepUp, StepUp } from "../../components/ui/StepUp";
import "./assistants.css";
import "../../styles/auth.css";
import "../../styles/projects.css";

type Preview = components["schemas"]["AuthorizationPreview"];
type State =
  | { name: "checking" }
  | { name: "ready"; preview: Preview }
  | { name: "unverified" }
  | { name: "off"; administrator: boolean }
  | { name: "faulty"; back: string }
  | { name: "failed"; message: string };

const HINT = "If you use Google, start again from your assistant after you sign in.";
const UNVERIFIED = ["client_not_verified", "redirect_not_allowed"];

export default function ConnectAssistant({ navigate }: { navigate: (href: string) => void }) {
  const [state, setState] = useState<State>({ name: "checking" });
  const [busy, setBusy] = useState(false);
  const [stale, setStale] = useState(false);
  const [error, setError] = useState("");
  const [several, setSeveral] = useState(false);
  const [google, setGoogle] = useState(false);
  const heading = useRef<HTMLHeadingElement>(null);
  const query = window.location.search;

  const title = state.name === "ready" ? `Connect ${state.preview.client_name}?`
    : state.name === "unverified" ? "We Could Not Verify This Assistant"
    : state.name === "off" ? "AI Assistants Are Off"
    : state.name === "failed" || state.name === "faulty" ? "We Could Not Check This Request"
    : "Checking the Request";

  useEffect(() => setPageTitle(state.name === "ready" ? "Connect an AI Assistant" : title), [state.name, title]);
  useEffect(() => { heading.current?.focus(); }, [state.name]);

  /** A refusal that decides the whole screen. False when the caller should say it instead. */
  const settle = useCallback(async (problem: Problem | undefined) => {
    const cause = problem?.checks?.problem;
    if (cause && UNVERIFIED.includes(cause)) setState({ name: "unverified" });
    else if (cause === "assistants_off") {
      const { data } = await apiClient.GET("/api/v1/auth/assistants");
      setState({ name: "off", administrator: data?.can_manage ?? false });
    } else if (problem?.checks?.redirect_to) setState({ name: "faulty", back: problem.checks.redirect_to });
    else return false;
    return true;
  }, []);

  const check = useCallback(async () => {
    try {
      await ensureCsrf();
      const { data, error: problem } = await apiClient.POST("/api/v1/oauth/request", { body: { query }, headers: writeHeaders() });
      if (data) setState({ name: "ready", preview: data });
      else if (!await settle(problem as Problem | undefined)) setState({ name: "failed", message: failure(problem as Problem | undefined, "Checking the request") });
    } catch {
      setState({ name: "failed", message: failure(undefined, "Checking the request") });
    }
  }, [query, settle]);

  useEffect(() => {
    // State is set only from the responses.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    void check();
    void apiClient.GET("/api/v1/auth/organizations").then(({ data }) => setSeveral((data?.items.length ?? 0) > 1), () => {});
    void apiClient.GET("/api/v1/auth/google").then(({ data }) => setGoogle(data?.enabled ?? false), () => {});
  }, [check]);

  async function connect(shown: Preview) {
    setBusy(true); setError("");
    const nothing = "Nothing was connected.";
    try {
      const { data, response, error: problem } = await apiClient.POST("/api/v1/oauth/consent", { body: { query, expected_organization_id: shown.organization_id }, headers: writeHeaders() });
      if (data) { window.location.assign(data.redirect_to); return; }
      if (needsStepUp(response)) setStale(true);
      else if ((problem as Problem | undefined)?.checks?.problem === "organization_changed") {
        await check();
        setError(`${nothing} Your organization changed in another tab. Check the organization above, then connect.`);
      }
      else if (!await settle(problem as Problem | undefined)) setError(`${nothing} ${failure(problem as Problem | undefined, "Connecting")}`);
    } catch {
      setError(`${nothing} ${failure(undefined, "Connecting")}`);
    }
    setBusy(false);
  }

  const chooser = `/sign-in/organization?return=${encodeURIComponent(window.location.pathname + query)}`;
  return <AuthLayout><main className="auth-main">
    <h1 ref={heading} tabIndex={-1}>{title}</h1>
    {state.name === "checking" && <p className="auth-subline" role="status">This takes a moment.</p>}
    {state.name === "unverified" && <p className="auth-subline">Nothing was connected. Go back to the assistant and try again. If it happens again, do not use it with XLR8 FLO.<ErrorReference /></p>}
    {state.name === "off" && <div className="auth-form">
      <p>Your organization administrator can switch them on.</p>
      {state.administrator && <a className="auth-link auth-footer-link" href="/settings/ai-assistants" onClick={event => { event.preventDefault(); navigate("/settings/ai-assistants"); }}>Open AI Assistants</a>}
    </div>}
    {/* Anyone can write such a request: the person decides whether to leave for the address in it. */}
    {state.name === "faulty" && <div className="auth-form">
      <p>Nothing was connected. The assistant sent a request we cannot use. Go back to it and try again.</p>
      <button type="button" onClick={() => window.location.assign(state.back)}>Go back to {new URL(state.back).host}</button>
      <ErrorReference />
    </div>}
    {state.name === "failed" && <div className="auth-form" role="alert">
      <p>Nothing was connected. {state.message}</p>
      <button type="button" onClick={() => { setState({ name: "checking" }); void check(); }}>Try again</button>
      <ErrorReference />
    </div>}
    {state.name === "ready" && <div className="auth-form">
      <dl className="project-facts assistant-facts">
        <KeyValue label="Assistant" help={null}>{state.preview.client_name}</KeyValue>
        <KeyValue label="Website" help={null}>{state.preview.client_host}</KeyValue>
        <KeyValue label="Organization" help={null}>{state.preview.organization_name}</KeyValue>
        <KeyValue label="It can read" help={null}>Projects, budgets, requisitions, purchase orders and approvals that you can see</KeyValue>
        <KeyValue label="It cannot" help={null}>Create, change or approve anything, or see bank and tax details</KeyValue>
      </dl>
      <p>Only connect an assistant you started connecting yourself. You can disconnect it in Your Preferences.</p>
      {state.preview.redirect_host !== state.preview.client_host && <p>After you agree, you go to {state.preview.redirect_host}.</p>}
      {state.preview.loopback && <div className="invite-box"><Warning aria-hidden="true" />This assistant runs on your computer, so we cannot confirm who made it. Continue only if you just started this from an app you trust.</div>}
      {stale ? <StepUp className="invite-box" googleHint={google ? HINT : undefined} /> : <button type="button" className="auth-primary" disabled={busy} aria-busy={busy} onClick={() => void connect(state.preview)}>
        {busy && <CircleNotch className="auth-spinner" aria-hidden="true" />}{busy ? "Connecting" : "Connect"}
      </button>}
      <button type="button" onClick={() => window.location.assign(state.preview.cancel_to)}>Cancel</button>
      {error && <p role="alert">{error}<ErrorReference /></p>}
      {several && <p>Not the right organization? <a className="auth-footer-link" href={chooser} onClick={event => { event.preventDefault(); navigate(chooser); }}>Switch organization first.</a></p>}
    </div>}
  </main></AuthLayout>;
}
