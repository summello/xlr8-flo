import type { DocumentTagsState } from "./DocumentTags";
import TagList from "./TagList";

/** Under the page title. Nothing at all when nothing is readable or chosen. */
export default function TagStrip({ tags }: { tags: DocumentTagsState }) {
  const chosen = (tags.data?.groups ?? []).flatMap(group => group.tags.filter(t => group.chosen.includes(t.id)).map(t => ({
    group_id: group.id, group_name: group.name, group_retired: group.retired, tag_id: t.id, tag_name: t.name, tag_swatch: t.swatch, tag_retired: t.retired,
  })));
  return <TagList tags={chosen} />;
}
