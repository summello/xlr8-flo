import type { TagSwatch } from "./swatches";

export default function Tag({ name, swatch }: { name: string; swatch: TagSwatch }) {
  return (
    <span className="tag" data-swatch={swatch} style={{ color: `var(--tag-${swatch})` }}>
      <span aria-hidden="true" className="tag-dot" />
      {name}
    </span>
  );
}
