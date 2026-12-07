import { useState } from "react";

import type { components } from "../../api/generated/schema";
import SwatchPicker from "../../components/tags/SwatchPicker";
import { swatchLabel, type TagSwatch } from "../../components/tags/swatches";
import TagList from "../../components/tags/TagList";
import Surface from "../../components/ui/Surface";

type DocumentTag = components["schemas"]["DocumentTagRead"];

const tag = (n: number, tag_name: string, tag_swatch: TagSwatch): DocumentTag => ({
  group_id: "g1",
  group_name: "Priority",
  group_retired: false,
  tag_id: `t${n}`,
  tag_name,
  tag_retired: false,
  tag_swatch,
});

// swatches are what the server would assign (E16-S08 golden vectors)
const SAMPLE_ROWS: { project: string; tags: DocumentTag[] }[] = [
  { project: "Depot roof", tags: [] },
  { project: "Fleet renewal", tags: [tag(1, "Strategic", "lime")] },
  {
    project: "Substation upgrade",
    tags: [tag(2, "Board-Approved", "teal"), tag(3, "FY27 Carryover", "teal"), tag(4, "<b>x</b>", "rose")],
  },
  {
    project: "Pump station retrofit",
    tags: [tag(5, "Strategic", "lime"), tag(6, "Regulatory", "indigo"), tag(7, "High", "teal"), tag(8, "Évaluation", "cyan")],
  },
  {
    project: "Water main renewal",
    tags: [
      tag(9, "Strategic", "lime"),
      tag(10, "Board-Approved", "teal"),
      tag(11, "FY27 Carryover", "teal"),
      tag(12, "Regulatory", "indigo"),
      tag(13, "Phase 2 Deferred", "indigo"),
      tag(14, "High", "teal"),
      tag(15, "Évaluation", "cyan"),
    ],
  },
];

export default function TagSwatchGallery() {
  const [swatch, setSwatch] = useState<TagSwatch>();
  return (
    <div className="status-gallery" data-testid="tag-swatches">
      <Surface as="section" aria-labelledby="tag-swatches-heading" className="status-gallery-group">
        <h2 id="tag-swatches-heading">Swatches</h2>
        <SwatchPicker legend="Tag colour" name="tag-swatch" value={swatch} onChange={setSwatch} />
        <p data-testid="tag-swatch-chosen">
          {swatch === undefined ? "No colour chosen. The tag takes one from its name." : `Chosen: ${swatchLabel(swatch)}`}
        </p>
      </Surface>
      <Surface as="section" aria-labelledby="tag-list-heading" className="status-gallery-group">
        <h2 id="tag-list-heading">Tags in a row</h2>
        <div className="tag-gallery-scroller" data-testid="tag-gallery-scroller">
          <table className="tag-gallery-table">
            <caption className="visually-hidden">Sample rows with tags</caption>
            <thead>
              <tr>
                <th scope="col">Project</th>
                <th scope="col">Tags</th>
              </tr>
            </thead>
            <tbody>
              {SAMPLE_ROWS.map((row) => (
                <tr data-testid={`row-${row.tags.length}`} key={row.project}>
                  <td>{row.project}</td>
                  <td>
                    <TagList tags={row.tags} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Surface>
    </div>
  );
}
