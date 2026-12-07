import { describe, expect, it } from "vitest";

import { placeBelow } from "./place-below";

const viewport = { width: 800, height: 600 };
const size = { width: 100, height: 80 };

describe("placeBelow", () => {
  it("goes below the anchor when there is room", () => {
    expect(placeBelow({ top: 100, bottom: 120, left: 50 }, size, 4, 8, viewport)).toEqual({ top: 124, left: 50 });
  });
  it("flips above when there is no room below but room above", () => {
    expect(placeBelow({ top: 540, bottom: 560, left: 50 }, size, 4, 8, viewport).top).toBe(540 - 4 - 80);
  });
  it("stays below when there is no room either way", () => {
    expect(placeBelow({ top: 30, bottom: 50, left: 50 }, { width: 100, height: 580 }, 4, 8, viewport).top).toBe(54);
  });
  it("clamps left to pad and to the viewport's right edge", () => {
    expect(placeBelow({ top: 100, bottom: 120, left: -20 }, size, 0, 8, viewport).left).toBe(8);
    expect(placeBelow({ top: 100, bottom: 120, left: 790 }, size, 0, 8, viewport).left).toBe(800 - 100 - 8);
  });
});
