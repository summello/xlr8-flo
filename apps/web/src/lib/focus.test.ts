import { afterEach, expect, it, vi } from "vitest";

import { focusSoon } from "./focus";

afterEach(() => vi.unstubAllGlobals());

it("focusSoon waits for a target that renders a few frames late", () => {
  const frames: FrameRequestCallback[] = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
  const focus = vi.fn();
  let el: HTMLElement | null = null;
  focusSoon(() => el);
  frames.shift()!(0);
  frames.shift()!(0);
  el = { focus } as unknown as HTMLElement;
  frames.shift()!(0);
  expect(focus).toHaveBeenCalledOnce();
  expect(frames).toHaveLength(0);
});

it("focusSoon gives up after its frame budget", () => {
  const frames: FrameRequestCallback[] = [];
  vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => frames.push(cb));
  let ran = 0;
  focusSoon(() => null, 3);
  while (frames.length) { frames.shift()!(0); ran++; }
  expect(ran).toBe(3);
});
