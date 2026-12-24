import type { TagSwatch } from "./swatches";

type Props = { name: string; swatch: TagSwatch; group?: string; retired?: boolean };

export default function Tag({ name, swatch, group, retired }: Props) {
  return (
    <span className={retired ? "tag tag-retired" : "tag"} data-swatch={swatch} style={{ color: `var(--tag-${swatch})` }}>
      <span aria-hidden="true" className="tag-dot" />
      {group === undefined ? null : <span className="visually-hidden">{group}: </span>}
      {name}
      {retired ? <span>Retired</span> : null}
    </span>
  );
}
