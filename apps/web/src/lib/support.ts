/** SUP-001: the correlation id of the latest failed API response (header only, never a body or URL). */
let last: string | null = null;

export const lastCorrelationId = (): string | null => last;

/** Called for every same-origin API response; only a failure with the header changes the value. */
export function recordResponse(response: Response): void {
  if (response.status < 400) return;
  const id = response.headers.get("x-correlation-id");
  if (id) last = id;
}

/** The reference to quote when several requests failed together: the last one that has any. */
export const latestReference = (failures: readonly { reference: string | null }[]): string | null =>
  failures.map((failure) => failure.reference).filter((reference) => reference !== null).at(-1) ?? null;

/** The correlation id a problem-details body carries, for a panel that shows its own failure. */
export const referenceOf = (problem: unknown): string | null =>
  (problem as { correlation_id?: string | null } | undefined)?.correlation_id ?? null;
