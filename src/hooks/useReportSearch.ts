import type { components } from 'src/api/openapi.generated';
import { useAuthHeaders } from 'src/hooks/useAuthHeaders';
import { resourceKey, useAsyncResource } from 'src/hooks/useAsyncResource';

export type ReportSearchResponse =
  components['schemas']['ReportSearchResponse'];
export type ReportSearchResult = components['schemas']['ReportSearchResult'];

/** The API's bound on one query (`SEARCH_QUERY_MAX_CHARS`). */
export const SEARCH_QUERY_MAX_CHARS = 500;
const SEARCH_LIMIT = 25;

/**
 * This tab's search terms, by an opaque key. History state carries only the
 * key, so the terms never reach the URL, the title or anything the browser
 * keeps after the tab's page is gone (STO-019).
 */
const rememberedSearches = new Map<string, string>();
const REMEMBERED_SEARCHES_MAX = 50;

/** Where the search page keeps its terms: an opaque key in history state. */
export interface SearchLocationState {
  searchKey: string;
}

/** History state for a search of `query`; null for a blank one. */
export function searchLocationState(query: string): SearchLocationState | null {
  const trimmed = query.trim().slice(0, SEARCH_QUERY_MAX_CHARS);
  if (!trimmed) return null;
  const searchKey = crypto.randomUUID();
  rememberedSearches.set(searchKey, trimmed);
  for (const oldest of rememberedSearches.keys()) {
    if (rememberedSearches.size <= REMEMBERED_SEARCHES_MAX) break;
    rememberedSearches.delete(oldest);
  }
  return { searchKey };
}

/** The terms a history entry names; blank once the page that made it is gone. */
export function searchQueryFromState(state: unknown): string {
  if (state && typeof state === 'object' && 'searchKey' in state) {
    const { searchKey } = state as { searchKey: unknown };
    if (typeof searchKey === 'string') {
      return rememberedSearches.get(searchKey) ?? '';
    }
  }
  return '';
}

async function searchError(response: Response): Promise<Error> {
  if (response.status === 503) {
    return new Error(
      'The search took too long. Try more specific or fewer common terms.',
    );
  }
  const data = (await response.json().catch(() => null)) as {
    detail?: unknown;
  } | null;
  if (typeof data?.detail === 'string') return new Error(data.detail);
  return new Error(`Search failed (${response.status})`);
}

/** Reports matching `query` that the current user can see; nothing while it is blank. */
export function useReportSearch(query: string, enabled: boolean) {
  const { authReady, authHeaders } = useAuthHeaders();
  const trimmed = query.trim().slice(0, SEARCH_QUERY_MAX_CHARS);
  const active = enabled && trimmed.length > 0;
  const { data, loading, error } =
    useAsyncResource<ReportSearchResponse | null>(
      active ? resourceKey(authReady, trimmed) : null,
      authReady && active
        ? async () => {
            // POST keeps the terms out of every URL, and so out of access logs.
            const response = await fetch('/api/v1/search/reports', {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                'X-Seizu-Csrf': '1',
                ...authHeaders(),
              },
              body: JSON.stringify({ query: trimmed, limit: SEARCH_LIMIT }),
            });
            if (!response.ok) throw await searchError(response);
            return (await response.json()) as ReportSearchResponse;
          }
        : null,
      null,
    );
  // Results of an earlier query stay in `data` while the next one loads.
  const current = data && data.query === trimmed ? data : null;
  return { response: active ? current : null, loading, error };
}
