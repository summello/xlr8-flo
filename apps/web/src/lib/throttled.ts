/** The message for a 429, or null when the response is not one with a usable Retry-After. */
export function throttledMessage(response: Response): string | null {
  const wait = Number(response.headers.get("Retry-After"));
  return response.status === 429 && wait > 0 ? `Too many requests. Wait ${wait} seconds and try again.` : null;
}
