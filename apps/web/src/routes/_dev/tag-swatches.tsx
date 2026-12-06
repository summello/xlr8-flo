import { useState } from "react";

import SwatchPicker from "../../components/tags/SwatchPicker";
import { swatchLabel, type TagSwatch } from "../../components/tags/swatches";
import Surface from "../../components/ui/Surface";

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
    </div>
  );
}
