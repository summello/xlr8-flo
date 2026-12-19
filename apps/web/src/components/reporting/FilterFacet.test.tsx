import { renderToStaticMarkup } from "react-dom/server";
import { expect, it } from "vitest";
import FilterFacet from "./FilterFacet";
import { readView } from "./model";
import type { Dimension } from "./filters";

const dimensions: Dimension[] = [
  { id: "fs", name: "Funding Source", selection: "multi", tags: [
    { id: "grant", name: "Grant", retired: false, swatch: "rose" },
    { id: "aaaaaaaa-0000-4000-8000-000000000002", name: "Old", retired: true, swatch: "violet" },
  ] },
];

it("renders one .tag per tag with the served swatch; (retired) stays outside the pill", () => {
  const html = renderToStaticMarkup(<FilterFacet view={readView("?tag=aaaaaaaa-0000-4000-8000-000000000002")} dimensions={dimensions} retry={() => {}} navigate={() => {}} />);
  expect(html).toContain('<span class="tag" data-swatch="rose"');
  expect(html).toContain('<span class="tag" data-swatch="violet"');
  expect(html.match(/class="tag"/g)).toHaveLength(2);
  expect(html).toMatch(/<\/span> \(retired\)/);
});
