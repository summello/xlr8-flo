import { describe, expect, it } from "vitest";

import {
  DEFAULT_GRID_PREFERENCES,
  gridPreferenceKey,
  loadGridPreferences,
  saveGridPreferences,
  type GridPreferences,
} from "./grid-preferences";

function memoryStorage(): Storage {
  const values = new Map<string, string>();
  return {
    clear: () => values.clear(),
    getItem: (key) => values.get(key) ?? null,
    key: (index) => [...values.keys()][index] ?? null,
    get length() {
      return values.size;
    },
    removeItem: (key) => values.delete(key),
    setItem: (key, value) => values.set(key, value),
  };
}

const preferences: GridPreferences = {
  density: "compact",
  views: [
    {
      columnOrder: ["reference", "name", "status"],
      columnPinning: { end: [], start: ["reference"] },
      columnSizing: { name: 240 },
      columnVisibility: { owner: false },
      density: "compact",
      filter: "plant",
      id: "plant-view",
      name: "Plant work",
      sort: { direction: "desc", id: "name" },
    },
  ],
};

describe("personal grid preferences", () => {
  it("keys preferences by both user and grid without touching shared record data", () => {
    expect(gridPreferenceKey("user/a", "projects grid")).toBe(
      "xlr8flo.preferences.user%2Fa.grid.projects%20grid",
    );
    expect(gridPreferenceKey("user/b", "projects grid")).not.toBe(
      gridPreferenceKey("user/a", "projects grid"),
    );
  });

  it("round-trips every required saved-view field and reports missing fields as invalid", () => {
    const storage = memoryStorage();
    saveGridPreferences(storage, "user-1", "projects", preferences);
    expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(preferences);

    const missingDensity = { ...preferences.views[0] } as Record<string, unknown>;
    delete missingDensity.density;
    storage.setItem(
      gridPreferenceKey("user-1", "projects"),
      JSON.stringify({ density: "compact", views: [missingDensity] }),
    );
    expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(
      DEFAULT_GRID_PREFERENCES,
    );
  });

  it("falls back safely for absent or malformed personal preferences", () => {
    const storage = memoryStorage();
    expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(
      DEFAULT_GRID_PREFERENCES,
    );
    storage.setItem(gridPreferenceKey("user-1", "projects"), "not json");
    expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(
      DEFAULT_GRID_PREFERENCES,
    );
  });
});


it("round trips project filters and grouping while retaining legacy views", () => {
  const storage = memoryStorage();
  const extended: GridPreferences = { ...preferences, views: preferences.views.map(view => ({ ...view, extra: { group_by: "status", status: "active", bu_id: "unit" } })) };
  saveGridPreferences(storage, "user-1", "projects", extended);
  expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(extended);
  saveGridPreferences(storage, "user-1", "projects", preferences);
  expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(preferences);
  for (const extra of [{ group_by: "invalid" }, { status: 3 }, { bu_id: false }]) {
    storage.setItem(gridPreferenceKey("user-1", "projects"), JSON.stringify({ ...preferences, views: [{ ...preferences.views[0], extra }] }));
    expect(loadGridPreferences(storage, "user-1", "projects")).toEqual(DEFAULT_GRID_PREFERENCES);
  }
});

it("keeps custom field filters in a view and rejects a view whose cf is not a filter list", () => {
  const storage = memoryStorage();
  const withExtra = (extra: unknown) => ({ ...preferences, views: [{ ...preferences.views[0]!, extra }] });
  const good = withExtra({ cf: [{ key: "capex", gte: { amount: "1.00", currency: "USD" } }, { key: "flag", eq: false }] });
  storage.setItem(gridPreferenceKey("u", "projects"), JSON.stringify(good));
  expect(loadGridPreferences(storage, "u", "projects")).toEqual(good);
  for (const cf of ["capex", { key: "capex" }, [{ eq: "x" }], [{ key: 3 }], [null]]) {
    storage.setItem(gridPreferenceKey("u", "projects"), JSON.stringify(withExtra({ cf })));
    expect(loadGridPreferences(storage, "u", "projects")).toEqual(DEFAULT_GRID_PREFERENCES);
  }
});

describe("one-time server migration", () => {
  it("uploads a local document when the server holds none, then drops the local key", async () => {
    const { vi } = await import("vitest");
    const { apiClient } = await import("../api/client");
    vi.stubGlobal("document", { cookie: "flo_csrf=t" });
    const storage = memoryStorage();
    const local: GridPreferences = { density: "compact", views: [] };
    saveGridPreferences(storage, "u1", "projects.list", local);
    const get = vi.spyOn(apiClient, "GET").mockResolvedValue({
      data: { grid_id: "projects.list", preferences: DEFAULT_GRID_PREFERENCES, stored: false },
    } as never);
    const put = vi.spyOn(apiClient, "PUT").mockResolvedValue({ response: { ok: true } } as never);
    const { loadServerGridPreferences } = await import("./grid-preferences");
    expect(await loadServerGridPreferences(storage, "u1", "projects.list")).toEqual(local);
    expect(put).toHaveBeenCalledTimes(1);
    expect(storage.getItem(gridPreferenceKey("u1", "projects.list"))).toBeNull();
    get.mockRestore();
    put.mockRestore();
    vi.unstubAllGlobals();
  });

  it("treats explicitly saved defaults as a stored row: the server wins and nothing is uploaded", async () => {
    const { vi } = await import("vitest");
    const { apiClient } = await import("../api/client");
    const storage = memoryStorage();
    saveGridPreferences(storage, "u1", "g", { density: "compact", views: [] });
    const get = vi.spyOn(apiClient, "GET").mockResolvedValue({
      data: { grid_id: "g", preferences: DEFAULT_GRID_PREFERENCES, stored: true },
    } as never);
    const put = vi.spyOn(apiClient, "PUT");
    const { loadServerGridPreferences } = await import("./grid-preferences");
    expect(await loadServerGridPreferences(storage, "u1", "g")).toEqual(DEFAULT_GRID_PREFERENCES);
    expect(put).not.toHaveBeenCalled();
    expect(storage.getItem(gridPreferenceKey("u1", "g"))).toBeNull();
    get.mockRestore();
    put.mockRestore();
  });

  it("returns null, keeping the local copy, when the server is unreachable", async () => {
    const { vi } = await import("vitest");
    const { apiClient } = await import("../api/client");
    const storage = memoryStorage();
    saveGridPreferences(storage, "u1", "g", { density: "compact", views: [] });
    const get = vi.spyOn(apiClient, "GET").mockRejectedValue(new Error("offline"));
    const { loadServerGridPreferences } = await import("./grid-preferences");
    expect(await loadServerGridPreferences(storage, "u1", "g")).toBeNull();
    expect(storage.getItem(gridPreferenceKey("u1", "g"))).not.toBeNull();
    get.mockRestore();
  });
});
