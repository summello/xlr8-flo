// Turns one capture into docs/design/ui-review-m7.matrix.json: node tests/review/matrix.mjs <REVIEW_OUT>
import { readFileSync, writeFileSync } from "node:fs";

const rows = (name) => readFileSync(`${process.argv[2]}/${name}`, "utf8").trim().split("\n").map((line) => JSON.parse(line));
const widths = [375, 768, 1024, 1440];
const states = ["normal", "loading", "empty", "error", "partial", "read-only"];
const routes = {};
for (const { route, state, theme, width, over, small, axe } of rows("cells.jsonl")) {
  const faults = [...(over > 0 ? ["overflow"] : []), ...axe.map((fault) => fault.split(":")[0]), ...(small.length > 0 ? ["small"] : [])];
  (((routes[route] ??= {})[state] ??= {})[theme] ??= [])[widths.indexOf(width)] = faults.join(" ") || "ok";
}
const why = { "/invite/:token": { all: "the screen takes the token out of its address: see /invite" } };
for (const { route, state, why: reason } of rows("absent.jsonl")) (why[route] ??= {})[state] ??= reason;
for (const route of new Set([...Object.keys(routes), ...Object.keys(why)])) {
  for (const state of states) (routes[route] ??= {})[state] ??= why[route]?.[state] ?? why[route]?.all ?? "";
}
const sorted = Object.fromEntries(Object.keys(routes).sort().map((route) => [route, routes[route]]));
const text = JSON.stringify({ widths, states, routes: sorted }, null, 1).replace(/\[\s+([^[\]]*?)\s+\]/g, (_, inner) => `[${inner.replace(/\s*\n\s*/g, " ")}]`);
writeFileSync(new URL("../../../../docs/design/ui-review-m7.matrix.json", import.meta.url), `${text}\n`);
