import { useState, useCallback, useRef } from 'react';
import { useAuthHeaders } from 'src/hooks/useAuthHeaders';

export interface QueryHistoryItem {
  history_id: string;
  user_id: string;
  query: string;
  executed_at: string;
  /** The plain-text question the query was generated from, if it was. */
  prompt?: string | null;
  /** The console query this entry is a run of. */
  thread_id?: string | null;
}

/** One query in the console, with every version of it that was run. */
export interface QueryHistoryThread {
  thread_id: string;
  user_id: string;
  title: string;
  created_at: string;
  updated_at: string;
  entry_count: number;
  latest: QueryHistoryItem;
}

export interface QueryHistoryThreadPage {
  items: QueryHistoryThread[];
  total: number;
  page: number;
  per_page: number;
}

export interface QueryHistoryPage {
  items: QueryHistoryItem[];
  total: number;
  page: number;
  per_page: number;
}

interface PageState<T> {
  loading: boolean;
  error: Error | null;
  /** The last page loaded, kept while the next one is on its way. */
  data: T | null;
}

/** A page of whatever a URL lists; only the latest request's answer lands. */
function usePage<T>() {
  const { authReady, checkAuthReady, authHeaders } = useAuthHeaders();
  const [state, setState] = useState<PageState<T>>({
    loading: false,
    error: null,
    data: null,
  });
  const seqRef = useRef(0);

  const fetchPage = useCallback(
    (url: string) => {
      if (!checkAuthReady()) return;
      seqRef.current += 1;
      const seq = seqRef.current;
      setState((s) => ({ ...s, loading: true, error: null }));

      fetch(url, { headers: authHeaders() })
        .then((res) => {
          if (!res.ok) throw new Error(`HTTP ${res.status}`);
          return res.json();
        })
        .then((data: T) => {
          if (seq === seqRef.current) {
            setState({ loading: false, error: null, data });
          }
        })
        .catch((err: Error) => {
          if (seq === seqRef.current) {
            setState({ loading: false, error: err, data: null });
          }
        });
    },
    [authHeaders, checkAuthReady],
  );

  return { ...state, authReady, fetchPage };
}

/** The runs recorded under one console query, newest first. */
export function useQueryHistory(threadId: string) {
  const { fetchPage, ...state } = usePage<QueryHistoryPage>();
  const fetchHistory = useCallback(
    (page: number = 1, perPage: number = 20) =>
      fetchPage(
        `/api/v1/query-history?page=${page}&per_page=${perPage}&thread_id=${encodeURIComponent(threadId)}`,
      ),
    [fetchPage, threadId],
  );
  return { ...state, fetchHistory };
}

const RUNS_PER_PAGE = 50;

/**
 * Every run of one console query, newest first, loaded a page at a time and
 * kept. `older` is how many are left to load, null until the first page
 * arrives.
 */
export function useAllRuns(threadId: string) {
  const { authReady, checkAuthReady, authHeaders } = useAuthHeaders();
  const [state, setState] = useState<{
    items: QueryHistoryItem[];
    older: number | null;
    loading: boolean;
    failed: boolean;
  }>({ items: [], older: null, loading: false, failed: false });
  // Each page is read from the last run loaded rather than by number, so a run
  // added elsewhere meanwhile cannot shift it.
  const lastRef = useRef<string | null>(null);
  const busyRef = useRef(false);

  const loadMore = useCallback(() => {
    if (!checkAuthReady() || busyRef.current) return;
    busyRef.current = true;
    const before = lastRef.current ? `&before=${lastRef.current}` : '';
    setState((s) => ({ ...s, loading: true, failed: false }));
    fetch(
      `/api/v1/query-history?per_page=${RUNS_PER_PAGE}&thread_id=${encodeURIComponent(threadId)}${before}`,
      { headers: authHeaders() },
    )
      .then((res) => {
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        return res.json();
      })
      .then((data: QueryHistoryPage) => {
        lastRef.current = data.items.at(-1)?.history_id ?? lastRef.current;
        busyRef.current = false;
        setState((s) => ({
          items: [...s.items, ...data.items],
          older: data.items.length ? data.total - data.items.length : 0,
          loading: false,
          failed: false,
        }));
      })
      .catch(() => {
        busyRef.current = false;
        setState((s) => ({ ...s, loading: false, failed: true }));
      });
    // `authReady` gives a new identity once there is a token to ask with.
  }, [authReady, authHeaders, checkAuthReady, threadId]);

  return { ...state, loadMore };
}

/** The user's console queries, most recently run first. */
export function useQueryThreads() {
  const { fetchPage, ...state } = usePage<QueryHistoryThreadPage>();
  const fetchThreads = useCallback(
    (page: number = 1, perPage: number = 20) =>
      fetchPage(`/api/v1/query-threads?page=${page}&per_page=${perPage}`),
    [fetchPage],
  );
  return { ...state, fetchThreads };
}

/** Rename a console query. Rejects when the server refuses it. */
export function useRenameQueryThread(): (
  threadId: string,
  title: string,
) => Promise<void> {
  const { authHeaders } = useAuthHeaders();
  return useCallback(
    async (threadId: string, title: string): Promise<void> => {
      const res = await fetch(
        `/api/v1/query-threads/${encodeURIComponent(threadId)}`,
        {
          method: 'PATCH',
          headers: { ...authHeaders(), 'Content-Type': 'application/json' },
          body: JSON.stringify({ title }),
        },
      );
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
    },
    [authHeaders],
  );
}

export function useFetchHistoryItem(): (
  historyId: string,
) => Promise<QueryHistoryItem | null> {
  const { checkAuthReady, authHeaders } = useAuthHeaders();

  return useCallback(
    async (historyId: string): Promise<QueryHistoryItem | null> => {
      if (!checkAuthReady()) return null;
      try {
        const res = await fetch(`/api/v1/query-history/${historyId}`, {
          headers: authHeaders(),
        });
        if (!res.ok) return null;
        return res.json() as Promise<QueryHistoryItem>;
      } catch {
        return null;
      }
    },
    [authHeaders, checkAuthReady],
  );
}
