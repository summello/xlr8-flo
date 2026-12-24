import type { Page } from "@playwright/test";
import type { components } from "../../src/api/generated/schema";

type Options = components["schemas"]["DocumentTagOptions"];
type Group = components["schemas"]["TagOptionGroup"];

export function tagGroup(n: number, name: string, tags: [string, Group["tags"][number]["swatch"], boolean?][], patch: Partial<Group> = {}): Group {
  return {
    id: `dddddddd-0000-4000-8000-${String(n).padStart(12, "0")}`, name, retired: false, editable: true, selection: "single", required: false, chosen: [],
    tags: tags.map(([tag, swatch, retired], i) => ({ id: `eeeeeeee-000${n}-4000-8000-${String(i).padStart(12, "0")}`, name: tag, swatch, retired: retired ?? false })),
    ...patch,
  };
}

/**
 * The two tag routes, for every screen that mounts the card. Register it after a fixture's catch-all.
 * A PUT applies to `state.options`, so the refetch shows what was saved.
 */
export async function stubTags(page: Page, options: Partial<Options> = {}) {
  const state = {
    options: { groups: [], can_edit: true, final: false, can_manage_groups: false, ...options } as Options,
    puts: [] as Record<string, string[]>[],
    /** Status the next reads / writes answer with; 0: succeed. */
    readStatus: 0,
    writeStatus: 0,
    writeBody: {} as Record<string, unknown>,
  };
  await page.route("**/api/v1/documents/*/*/tags/options", route => state.readStatus
    ? route.fulfill({ status: state.readStatus, contentType: "application/problem+json", body: JSON.stringify({ status: state.readStatus, correlation_id: "ref-tags" }) })
    : route.fulfill({ json: state.options }));
  await page.route("**/api/v1/documents/*/*/tags", route => {
    const { groups } = route.request().postDataJSON() as { groups: Record<string, string[]> };
    state.puts.push(groups);
    if (state.writeStatus) return route.fulfill({ status: state.writeStatus, contentType: "application/problem+json", body: JSON.stringify({ status: state.writeStatus, ...state.writeBody }) });
    state.options = { ...state.options, groups: state.options.groups.map(g => ({ ...g, chosen: groups[g.id] ?? g.chosen })) };
    return route.fulfill({ json: [] });
  });
  return state;
}
