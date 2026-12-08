import { apiClient } from "../../api/client";
import { putServerGridPreferences, type GridViewDefinition } from "../../lib/grid-preferences";
import { MINE_LABEL, type Target } from "./model";
import { isTarget, pathFor } from "./views";

export const HOME_GRID = "dashboard.home";
// ponytail: 8 cards × ≤7 requests each; raise with a multi-code value route.
export const HOME_LIMIT = 8;

/** A pointer to figures or to a saved view, never their data; no stored string is ever navigated to. */
export type HomeCard =
  | { id: string; name: string; card: "figures"; scope: Target }
  | { id: string; name: string; card: "view"; viewId: string };

export const DEFAULT_HOME: HomeCard[] = [{ id: "default-mine", name: MINE_LABEL, card: "figures", scope: { kind: "mine" } }];

const isText = (value: unknown) => typeof value === "string" && value !== "";

export function isHomeCard(value: unknown): value is HomeCard {
  if (typeof value !== "object" || value === null) return false;
  const card = value as Record<string, unknown>;
  if (!isText(card.id) || !isText(card.name) || (card.name as string).length > 120) return false;
  return card.card === "figures" ? isTarget(card.scope) : card.card === "view" && isText(card.viewId);
}

export const sameCard = (a: HomeCard, b: HomeCard): boolean =>
  a.card === "figures" ? b.card === "figures" && pathFor(a.scope) === pathFor(b.scope) : b.card === "view" && a.viewId === b.viewId;

export const scopeHref = (scope: Target): string => pathFor(scope);

/** Null = could not load, so the caller must not write over what it never received. */
export async function loadHome(): Promise<{ cards: HomeCard[]; stored: boolean } | null> {
  try {
    const { data } = await apiClient.GET("/api/v1/me/grid-preferences/{grid_id}", { params: { path: { grid_id: HOME_GRID } } });
    if (!data) return null;
    if (!data.stored) return { cards: DEFAULT_HOME, stored: false };
    return { cards: (data.preferences.views as unknown[]).filter(isHomeCard).slice(0, HOME_LIMIT), stored: true };
  } catch {
    return null;
  }
}

// ponytail: last write wins across tabs (E17-S06); add If-Match to the preference PUT if a card is reported lost.
// `density` is required by the document shape and ignored here.
export const saveHome = (cards: HomeCard[]): Promise<boolean> =>
  putServerGridPreferences(HOME_GRID, { density: "comfortable", views: cards as unknown as GridViewDefinition[] });
