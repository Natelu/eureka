import { useEffect, useState } from 'react';

export type Load<T> =
  | { status: 'idle' | 'loading' }
  | { status: 'error'; code: number }
  | { status: 'ready'; data: T };

export const oa = ['/alpha/admin/','/ops/admin/'].includes(location.pathname);
export const root = oa ? location.pathname : '/admin/';
export const api = (path: string, params?: URLSearchParams) =>
  `${root}api/${path}${params ? `?${params.toString()}` : ''}`;

export function useRead<T>(url: string | null, revision: number): Load<T> {
  const [state, setState] = useState<{ url: string; revision: number; value: Load<T> }>();
  useEffect(() => {
    if (!url) return;
    const req = new AbortController();
    const update = (value: Load<T>) => {
      if (!req.signal.aborted) setState({ url, revision, value });
    };
    void (async () => {
      try {
        const response = await fetch(url, {
          method: 'GET',
          credentials: 'same-origin',
          cache: 'no-store',
          headers: { Accept: 'application/json' },
          signal: req.signal,
          redirect: 'error',
        });
        if (!response.ok) {
          update({ status: 'error', code: response.status });
          return;
        }
        if (!response.headers.get('content-type')?.startsWith('application/json')) {
          update({ status: 'error', code: 502 });
          return;
        }
        update({ status: 'ready', data: (await response.json()) as T });
      } catch {
        update({ status: 'error', code: 0 });
      }
    })();
    return () => req.abort();
  }, [url, revision]);
  if (!url) return { status: 'idle' };
  if (state?.url !== url || state.revision !== revision) return { status: 'loading' };
  return state.value;
}
