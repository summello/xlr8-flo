import { apiClient } from "../api/client";
import type { components } from "../api/generated/schema";
import { writeHeaders } from "../features/auth/api";
import { isReadOnly } from "./read-only";

export type GridDensity = "comfortable" | "compact";

export type GridViewDefinition = {
  extra?: { group_by?: "status" | "bu"; status?: string; bu_id?: string; cf?: components["schemas"]["FieldFilter"][] };
  columnOrder: string[];
  columnPinning: { end: string[]; start: string[] };
  columnSizing: Record<string, number>;
  columnVisibility: Record<string, boolean>;
  density: GridDensity;
  filter: string;
  id: string;
  name: string;
  sort: { direction: "asc" | "desc"; id: string } | null;
};

export type GridPreferences = {
  density: GridDensity;
  views: GridViewDefinition[];
};

export const DEFAULT_GRID_PREFERENCES: GridPreferences = {
  density: "comfortable",
  views: [],
};

export function gridPreferenceKey(userId: string, gridId: string): string {
  return `xlr8flo.preferences.${encodeURIComponent(userId)}.grid.${encodeURIComponent(gridId)}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isStringArray(value: unknown): value is string[] {
  return Array.isArray(value) && value.every((item) => typeof item === "string");
}

/** Shape only: the server validates keys and operands on every list request. */
export function isFieldFilters(value: unknown): value is components["schemas"]["FieldFilter"][] {
  return Array.isArray(value) && value.every((item) => isRecord(item) && typeof item.key === "string");
}

function isDensity(value: unknown): value is GridDensity {
  return value === "comfortable" || value === "compact";
}

function isView(value: unknown): value is GridViewDefinition {
  if (!isRecord(value) || !isRecord(value.columnPinning) || !isRecord(value.columnSizing)) {
    return false;
  }
  if (!isRecord(value.columnVisibility)) return false;

  const sort = value.sort;
  const validSort =
    sort === null ||
    (isRecord(sort) &&
      typeof sort.id === "string" &&
      (sort.direction === "asc" || sort.direction === "desc"));

  return (
    typeof value.id === "string" &&
    typeof value.name === "string" &&
    typeof value.filter === "string" &&
    isDensity(value.density) &&
    isStringArray(value.columnOrder) &&
    isStringArray(value.columnPinning.start) &&
    isStringArray(value.columnPinning.end) &&
    Object.values(value.columnSizing).every((size) => typeof size === "number") &&
    Object.values(value.columnVisibility).every((visible) => typeof visible === "boolean") &&
    validSort &&
    (value.extra === undefined || (isRecord(value.extra) &&
      (value.extra.group_by === undefined || value.extra.group_by === "status" || value.extra.group_by === "bu") &&
      (value.extra.status === undefined || typeof value.extra.status === "string") &&
      (value.extra.bu_id === undefined || typeof value.extra.bu_id === "string") &&
      (value.extra.cf === undefined || isFieldFilters(value.extra.cf))))
  );
}

export function loadGridPreferences(
  storage: Pick<Storage, "getItem">,
  userId: string,
  gridId: string,
): GridPreferences {
  const raw = storage.getItem(gridPreferenceKey(userId, gridId));
  if (raw === null) return DEFAULT_GRID_PREFERENCES;

  try {
    const parsed: unknown = JSON.parse(raw);
    if (!isRecord(parsed) || !isDensity(parsed.density) || !Array.isArray(parsed.views)) {
      return DEFAULT_GRID_PREFERENCES;
    }
    if (!parsed.views.every(isView)) return DEFAULT_GRID_PREFERENCES;
    return { density: parsed.density, views: parsed.views };
  } catch {
    return DEFAULT_GRID_PREFERENCES;
  }
}

export function saveGridPreferences(
  storage: Pick<Storage, "setItem">,
  userId: string,
  gridId: string,
  preferences: GridPreferences,
): void {
  storage.setItem(gridPreferenceKey(userId, gridId), JSON.stringify(preferences));
}

/** Network write delay for saved preferences; not a motion duration, so no --duration token applies. */
export const GRID_SAVE_DELAY_MS = 1000;

/**
 * XFN-003: the server copy wins. When it holds no row (`stored` false, not merely default values) and this browser holds a document under the old
 * local key, that document is uploaded once and the local key removed. Null = server unreachable.
 */
export async function loadServerGridPreferences(
  storage: Pick<Storage, "getItem" | "removeItem">,
  userId: string,
  gridId: string,
): Promise<GridPreferences | null> {
  try {
    const { data } = await apiClient.GET("/api/v1/me/grid-preferences/{grid_id}", {
      params: { path: { grid_id: gridId } },
    });
    if (!data) return null;
    const stored = loadGridPreferences(storage, userId, gridId);
    if (!data.stored && storage.getItem(gridPreferenceKey(userId, gridId)) !== null) {
      if (!(await putServerGridPreferences(gridId, stored))) return null;
      storage.removeItem(gridPreferenceKey(userId, gridId));
      return stored;
    }
    storage.removeItem(gridPreferenceKey(userId, gridId));
    return loadFromServerDocument(data.preferences);
  } catch {
    return null;
  }
}

function loadFromServerDocument(doc: unknown): GridPreferences {
  const raw = { getItem: () => JSON.stringify(doc) };
  return loadGridPreferences(raw, "", "");
}

export async function putServerGridPreferences(gridId: string, preferences: GridPreferences): Promise<boolean> {
  // A suspended organization is read-only: a grid change lasts for the page visit and raises no alert.
  if (isReadOnly()) return false;
  try {
    const { response } = await apiClient.PUT("/api/v1/me/grid-preferences/{grid_id}", {
      params: { path: { grid_id: gridId } },
      body: preferences as never,
      headers: writeHeaders(),
    });
    return response.ok;
  } catch {
    return false;
  }
}
