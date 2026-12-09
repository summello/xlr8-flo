import { apiClient } from "../../api/client";
import type { components } from "../../api/generated/schema";
import type { Target, View } from "./model";

/** E16-S10 P6; the API refuses more (customfields/labels.py `matching_roots`). */
export const MAX_TAGS = 10, MAX_NO_VALUE = 5;
export type Dimension = components["schemas"]["ReportDimensionRead"];
export type FilterQuery = { tag?: string[]; no_value?: string[] };
export type Draft = { tags: string[]; noValue: string[] };

/** Project routes refuse filters (E16-S10 P3), so nothing is ever sent for one. */
export const filterQuery = (target: Target, view: View): FilterQuery => target.kind === "project" ? {} : {
  ...(view.tags?.length ? { tag: view.tags } : {}),
  ...(view.noValue?.length ? { no_value: view.noValue } : {}),
};

export const hasFilters = (view: View): boolean => !!(view.tags?.length || view.noValue?.length);

/** The drafts the server cannot answer usefully. `groupId` is null for the limits. */
export function checkDraft(draft: Draft, dimensions: Dimension[]): { groupId: string | null; message: string }[] {
  const problems: { groupId: string | null; message: string }[] = dimensions
    .filter(group => draft.noValue.includes(group.id) && group.tags.some(tag => draft.tags.includes(tag.id)))
    .map(group => ({ groupId: group.id, message: `Choose tags or (No value) in ${group.name}, not both. A project with no ${group.name} tag cannot also have one.` }));
  if (draft.tags.length > MAX_TAGS || draft.noValue.length > MAX_NO_VALUE) problems.push({ groupId: null, message: `Choose at most ${MAX_TAGS} tags and ${MAX_NO_VALUE} (No value) groups.` });
  return problems;
}

/** `applied` names every tag with its group (TAG-012); `unknown` ids are in no dimension, so have no name. */
export function filterLabels(view: View, dimensions: Dimension[]): { applied: string[]; unknown: string[] } {
  const tags = view.tags ?? [], noValue = view.noValue ?? [];
  const applied = dimensions.flatMap(group => {
    const names = group.tags.filter(tag => tags.includes(tag.id)).map(tag => tag.name);
    if (noValue.includes(group.id)) names.push("(No value)");
    return names.length ? [`${group.name}: ${names.join(", ")}`] : [];
  });
  const tagIds = new Set(dimensions.flatMap(group => group.tags.map(tag => tag.id)));
  const groupIds = new Set(dimensions.map(group => group.id));
  return { applied, unknown: [...tags.filter(id => !tagIds.has(id)), ...noValue.filter(id => !groupIds.has(id))] };
}

/** Null = could not load; a reader without the grant simply has no dimensions. */
export async function loadDimensions(): Promise<Dimension[] | null> {
  try {
    const { data, response } = await apiClient.GET("/api/v1/reporting/dimensions");
    return data ?? ([403, 404].includes(response.status) ? [] : null);
  } catch {
    return null;
  }
}
