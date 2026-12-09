export type Box = { width: number; height: number };

/** Below the anchor, or above it when there is no room below; clamped inside the viewport by `pad`. */
export function placeBelow(
  anchor: Pick<DOMRect, "top" | "bottom" | "left">,
  size: Box,
  gap: number,
  pad: number,
  viewport: Box,
): { top: number; left: number } {
  const below = anchor.bottom + gap;
  const top =
    below + size.height + pad > viewport.height && anchor.top - gap - size.height >= pad
      ? anchor.top - gap - size.height
      : below;
  const left = Math.max(pad, Math.min(anchor.left, viewport.width - size.width - pad));
  return { top, left };
}

export function tokenPixels(token: string): number {
  return Number.parseFloat(getComputedStyle(document.documentElement).getPropertyValue(token));
}
