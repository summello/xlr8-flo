import { useCallback, useEffect, useRef, useState } from "react";

export type Loaded<T> = { data: T | null; error: string | null; reference: string | null; loading: boolean; reload: () => void; set: (value: T) => void };

/** Thrown by a fetcher that knows which failure to quote (SUP-001). */
export class LoadFailure extends Error {
  constructor(message: string, readonly reference: string | null) { super(message); }
}

/** Thrown by a fetcher when the person may no longer read this: what was loaded is forgotten. */
export class AccessEnded extends Error {}

/** One section's request: its own loading and error state, so a failing card never blanks the others (UX-004). */
export function useLoad<T>(fetcher: () => Promise<T>, deps: readonly unknown[]): Loaded<T> {
  const [state, setState] = useState<Omit<Loaded<T>, "reload" | "set">>({ data: null, error: null, reference: null, loading: true });
  const [tick, setTick] = useState(0);
  const latest = useRef(fetcher);
  useEffect(() => { latest.current = fetcher; });
  const key = JSON.stringify(deps);
  useEffect(() => {
    let active = true;
    // The effect starts the request; state is set only from its response.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setState(s => ({ ...s, loading: true }));
    latest.current().then(
      data => { if (active) setState({ data, error: null, reference: null, loading: false }); },
      (e: unknown) => { if (active) setState(s => ({ data: e instanceof AccessEnded ? null : s.data, error: e instanceof Error ? e.message : "Loading failed.", reference: e instanceof LoadFailure ? e.reference : null, loading: false })); },
    );
    return () => { active = false; };
  }, [key, tick]);
  const reload = useCallback(() => setTick(n => n + 1), []);
  const set = useCallback((data: T) => setState({ data, error: null, reference: null, loading: false }), []);
  return { ...state, reload, set };
}
