import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import GraduationTable from "./GraduationTable";
import type { TriggerRow } from "./model";

// Plant 4: a cost or action typed into the web app cannot equal these made-up ones.
const row: TriggerRow = {
  id: "neon_storage", label: "Neon storage", current: null, trigger_text: "limit from the API", unit: null,
  share_percent: null, step: null, status: "not_measured", reason: "reason from the API", owner: "owner from the API",
  action: "action from the API", cost: "cost from the API", measured_at: null, stale: false,
};

describe("GraduationTable", () => {
  it("renders limit, owner, action and cost from the response", () => {
    const markup = renderToStaticMarkup(<GraduationTable rows={[row]} />);
    for (const [column, value] of [["Limit", row.trigger_text], ["Owner", row.owner], ["Agreed Action", row.action], ["Cost", row.cost]]) {
      expect(markup).toContain(`<td data-label="${column}" role="cell"><div>${value}</div></td>`);
    }
  });
});
