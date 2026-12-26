import { resetUnread } from "../../features/notifications/unread";
import { ArrowRight } from "@phosphor-icons/react";
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import CommandMenu from "../command/CommandMenu";
import Tour, { type TourOutcome } from "../onboarding/Tour";
import {
  DEFAULT_PERMISSIONS,
  type Command,
  type Phase,
} from "../command/registry";
import { apiClient } from "../../api/client";
import { writeHeaders } from "../../features/auth/api";
import type { components } from "../../api/generated/schema";
import { setDemoTitle } from "../../lib/page-title";
import { setFormatPreferences } from "../../lib/preferences";
import { syncThemePreference } from "../../lib/theme";
import { useFocusOnRouteChange } from "../../lib/focus";
import Surface from "../ui/Surface";
import { applyOrganization, clearRefusal, isReadOnly, useTenantStatus } from "../../lib/read-only";
import AccessEnded from "./AccessEnded";
import RefusedWriteAlert from "./RefusedWriteAlert";
import TenantStatusStrip from "./TenantStatusStrip";
import Header from "./Header";
import Sidebar from "./Sidebar";
import SkipLink from "./SkipLink";
import type { Breadcrumb } from "./Breadcrumbs";

type TourSteps = components["schemas"]["OnboardingTour"]["steps"];

export type ShellRoute = {
  activeHref: string;
  breadcrumbs: readonly Breadcrumb[];
  description: string;
  path: string;
  phase: Phase;
  title: string;
};

/** The modules switched off for this organization, or why that is not known yet. */
export type Features = readonly string[] | "loading" | "failed";

type AppShellProps = {
  children?: ReactNode;
  /** Owned by the root route, which also gates the screens; filled from /me here. */
  disabledFeatures?: readonly string[];
  onDisabledFeatures?: (features: Features) => void;
  navigate: (href: string) => void;
  route: ShellRoute;
};

export default function AppShell({ children, disabledFeatures, navigate, onDisabledFeatures, route }: AppShellProps) {
  const [commandOpen, setCommandOpen] = useState(false);
  // From /me, so from the session's organization; never from the URL or storage.
  const [demo, setDemo] = useState(false);
  const tenant = useTenantStatus();
  const suspended = tenant.readOnlyUntil !== null;
  // The command menu's set; a suspended organization cannot create (TEN-007).
  const permissions = useMemo(() => suspended ? new Set([...DEFAULT_PERMISSIONS].filter((permission) => permission !== "project.create")) : DEFAULT_PERMISSIONS, [suspended]);
  const [mobileNavigationOpen, setMobileNavigationOpen] = useState(false);
  const [commandReturnFocus, setCommandReturnFocus] = useState<HTMLElement | null>(null);
  const [tourOpen, setTourOpen] = useState(false);
  const [tourSteps, setTourSteps] = useState<TourSteps | "loading" | "failed">("loading");
  const [tourReturnFocus, setTourReturnFocus] = useState<HTMLElement | null>(null);
  // The stored tour state and /me's ETag; a replay or a failed save never changes them.
  const tourState = useRef<{ value: string | undefined; etag: string | null }>({ value: undefined, etag: null });
  // True only while the auto-opened first run is open; cleared synchronously by its first close, so a replay never writes.
  const tourWritable = useRef(false);
  // Bumped when a replay opens: an automatic load still in flight is then stale and must not open or arm the save.
  const tourRun = useRef(0);
  const mainRef = useRef<HTMLElement>(null);
  const mobileTriggerRef = useRef<HTMLButtonElement>(null);
  const announcement = useFocusOnRouteChange(route.path, route.title, mainRef);

  // A refusal belongs to the page that met it.
  useEffect(() => clearRefusal(), [route.path]);

  const openCommandMenu = () => {
    setCommandReturnFocus(
      document.activeElement instanceof HTMLElement ? document.activeElement : null,
    );
    setCommandOpen(true);
  };

  // ponytail: four list routes also fetch /me for their user id; share one query if the extra request shows.
  useEffect(() => {
    let active = true; // an answer that arrives after sign-out belongs to the person who left
    void apiClient.GET("/api/v1/auth/me").then(({ data, response }) => {
      if (!active) return;
      if (!data) return onDisabledFeatures?.("failed");
      const isDemo = data.organization?.demo === true;
      setDemo(isDemo);
      setDemoTitle(isDemo);
      applyOrganization(data.organization);
      onDisabledFeatures?.(data.organization?.disabled_features ?? []);
      setFormatPreferences({ locale: data.locale, timeZone: data.time_zone });
      syncThemePreference(data.theme);
      tourState.current = { value: data.onboarding_tour, etag: response.headers.get("ETag") };
      // Auto-open only for "pending", and only once the steps arrive: a failure leaves it pending for the next load.
      if (data.onboarding_tour === "pending") {
        const run = tourRun.current;
        void apiClient.GET("/api/v1/me/onboarding-tour").then(({ data: tour }) => {
          if (!active || !tour || run !== tourRun.current) return;
          setTourSteps(tour.steps);
          setTourReturnFocus(null);
          tourWritable.current = true;
          setTourOpen(true);
        }).catch(() => { /* Offered again on the next load. */ });
      }
    }).catch(() => { if (active) onDisabledFeatures?.("failed"); }); // Browser defaults stay in force.
    return () => {
      active = false;
      onDisabledFeatures?.("loading"); // the next person's organization may differ
    };
  }, [onDisabledFeatures]);

  // Signing out leaves the shell; the sign-in screens are not a demo tenant's pages.
  useEffect(() => () => { setDemoTitle(false); resetUnread(); }, []);

  const loadTour = useCallback(() => {
    setTourSteps("loading");
    void apiClient.GET("/api/v1/me/onboarding-tour").then(({ data }) => setTourSteps(data ? data.steps : "failed"))
      .catch(() => setTourSteps("failed"));
  }, []);

  const openTour = useCallback((returnFocusTo: HTMLElement | null) => {
    tourRun.current += 1;
    tourWritable.current = false;
    setTourReturnFocus(returnFocusTo);
    setTourOpen(true);
    loadTour();
  }, [loadTour]);

  const closeTour = useCallback((outcome: TourOutcome) => {
    setTourOpen(false);
    const write = tourWritable.current && tourState.current.value === "pending" && !isReadOnly();
    tourWritable.current = false;
    if (!write) return; // a replay never writes
    const save = async (etag: string | null) => apiClient.PATCH("/api/v1/auth/me", {
      body: { onboarding_tour: outcome },
      headers: { ...writeHeaders(), ...(etag ? { "If-Match": etag } : {}) },
    });
    void (async () => {
      let { response } = await save(tourState.current.etag);
      if (response.status === 409) {
        const fresh = await apiClient.GET("/api/v1/auth/me");
        tourState.current = { value: fresh.data?.onboarding_tour, etag: fresh.response.headers.get("ETag") };
        if (tourState.current.value !== "pending") return;
        ({ response } = await save(tourState.current.etag));
      }
      if (response.ok) tourState.current.value = outcome;
    })().catch(() => { /* The tour returns next load. */ });
  }, []);

  const executeCommand = useCallback((command: Command) => navigate(command.href), [navigate]);

  useEffect(() => {
    const onShortcut = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        if (commandOpen) {
          event.preventDefault();
          event.stopImmediatePropagation();
          setCommandOpen(false);
          return;
        }
        if (mobileNavigationOpen) {
          event.preventDefault();
          event.stopImmediatePropagation();
          setMobileNavigationOpen(false);
          return;
        }
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLocaleLowerCase() === "k") {
        event.preventDefault();
        if (tourOpen) return;
        openCommandMenu();
      }
    };
    window.addEventListener("keydown", onShortcut, true);
    return () => window.removeEventListener("keydown", onShortcut, true);
  }, [commandOpen, mobileNavigationOpen, tourOpen]);

  if (tenant.accessEnded) return <AccessEnded navigate={navigate} />;

  return (
    <div className="app-shell" data-phase={route.phase}>
      <SkipLink />
      <Sidebar
        activeHref={route.activeHref}
        disabledFeatures={disabledFeatures}
        mobileOpen={mobileNavigationOpen}
        mobileTriggerRef={mobileTriggerRef}
        onMobileOpenChange={setMobileNavigationOpen}
        onNavigate={navigate}
      />
      <div className="app-workspace">
        <div className="app-top">
        <Header
          breadcrumbs={route.breadcrumbs}
          mobileTriggerRef={mobileTriggerRef}
          administrator={tenant.administrator}
          onNavigate={navigate}
          onOpenCommandMenu={openCommandMenu}
          onOpenMobileNavigation={() => setMobileNavigationOpen(true)}
          onOpenTour={openTour}
          routePath={route.path}
        />
        {demo || tenant.readOnlyUntil ? <TenantStatusStrip administrator={tenant.administrator} demo={demo} readOnlyUntil={tenant.readOnlyUntil} /> : null}
        </div>
        <main aria-labelledby="page-title" id="main-content" ref={mainRef} tabIndex={-1}>
          <div className="page-heading">
            <p>{route.phase}</p>
            <h1 id="page-title">{route.title}</h1>
          </div>
          {tenant.refused ? <RefusedWriteAlert path={route.path} /> : null}
          {children ?? (
            <Surface as="section" aria-labelledby="workspace-heading" className="empty-state">
              <ArrowRight aria-hidden="true" weight="regular" />
              <div>
                <h2 id="workspace-heading">Shell route ready</h2>
                <p>{route.description}</p>
              </div>
            </Surface>
          )}
        </main>
      </div>
      <p aria-atomic="true" aria-live="polite" className="visually-hidden" data-testid="route-announcer">
        {announcement}
      </p>
      <Tour onClose={closeTour} onRetry={loadTour} open={tourOpen} returnFocusTo={tourReturnFocus} steps={tourSteps} />
      <CommandMenu
        disabledFeatures={disabledFeatures}
        onOpenChange={setCommandOpen}
        onSelect={executeCommand}
        open={commandOpen}
        permissions={permissions}
        returnFocusTo={commandReturnFocus}
      />
    </div>
  );
}
