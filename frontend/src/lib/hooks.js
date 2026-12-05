/** Small data-fetching hooks. No caching library, no hidden retries. */
import { useCallback, useEffect, useRef, useState } from 'react';
import { AuthRequiredError } from './api.js';

export function useApi(loader, deps = [], { pollMs = 0, enabled = true } = {}) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(Boolean(enabled));
  const [authRequired, setAuthRequired] = useState(false);
  const mounted = useRef(true);
  const loaderRef = useRef(loader);
  loaderRef.current = loader;

  const run = useCallback(async () => {
    if (!enabled) return;
    setLoading(true);
    try {
      const result = await loaderRef.current();
      if (!mounted.current) return;
      setData(result);
      setError(null);
      setAuthRequired(false);
    } catch (err) {
      if (!mounted.current) return;
      if (err instanceof AuthRequiredError) setAuthRequired(true);
      setError(err);
    } finally {
      if (mounted.current) setLoading(false);
    }
  }, [enabled]);

  useEffect(() => {
    mounted.current = true;
    run();
    return () => {
      mounted.current = false;
    };
    //: ``enabled`` belongs in the dependency list: a query that starts disabled and
    //: becomes enabled later (a dialog opening, an operator pressing "Evaluate")
    //: must fetch at that moment. Leaving it out meant the fetch simply never
    //: happened, and the caller rendered its loading state forever.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, enabled]);

  useEffect(() => {
    if (!pollMs || !enabled) return undefined;
    const timer = setInterval(run, pollMs);
    return () => clearInterval(timer);
  }, [pollMs, enabled, run]);

  return { data, error, loading, authRequired, refresh: run, setData };
}

export function useLocalState(key, initial) {
  const [value, setValue] = useState(() => {
    try {
      const raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : initial;
    } catch {
      return initial;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      /* storage may be unavailable; the value still lives for this session */
    }
  }, [key, value]);
  return [value, setValue];
}
