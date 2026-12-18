import { useEffect, useState } from 'react';

import type { components } from 'src/api/openapi.generated';
import { useAuthHeaders } from 'src/hooks/useAuthHeaders';
import { resourceKey, useAsyncResource } from 'src/hooks/useAsyncResource';

export type SearchResponse = components['schemas']['SearchResponse'];
export type SearchSection =
  components['schemas']['SearchResponse']['sections'][number];
export type ReportSearchResult = components['schemas']['ReportSearchResult'];
export type ResourceSearchResult =
  components['schemas']['ResourceSearchResult'];
export type SearchSuggestion = components['schemas']['SearchSuggestion'];
export type SearchSegment = components['schemas']['SearchSegment'];

/** The API's bound on one query (`SEARCH_QUERY_MAX_CHARS`). */
export const SEARCH_QUERY_MAX_CHARS = 500;
/** The API's bound on what autocomplete sends (`SUGGEST_QUERY_MAX_CHARS`). */
const SUGGEST_QUERY_MAX_CHARS = 200;
/** Results per section. */
const SEARCH_LIMIT = 25;
const SUGGEST_LIMIT = 8;
/** How long typing must pause before suggestions are fetched. */
const SUGGEST_DELAY_MS = 150;

/** Where the search page keeps its terms and tab: router history state, never the URL (STO-019). */
export interface SearchLocationState {
  query: string;
  section?: SearchSection;
}

export function searchLocationState(
  query: string,
  section?: SearchSection,
): SearchLocationState {
  const state: SearchLocationState = {
    query: query.trim().slice(0, SEARCH_QUERY_MAX_CHARS),
  };
  if (section) state.section = section;
  return state;
}

export function searchQueryFromState(state: unknown): string {
  if (state && typeof state === 'object' && 'query' in state) {
    const { query } = state as { query: unknown };
    if (typeof query === 'string') return query;
  }
  return '';
}

export function searchSectionFromState(state: unknown): SearchSection | null {
  if (state && typeof state === 'object' && 'section' in state) {
    const { section } = state as { section: unknown };
    if (typeof section === 'string') return section as SearchSection;
  }
  return null;
}

async function searchError(response: Response): Promise<Error> {
  if (response.status === 503) {
    return new Error(
      'The search took too long. Try more specific or fewer common terms.',
    );
  }
  const data = (await response.json().catch(() => null)) as {
    error?: unknown;
    detail?: unknown;
  } | null;
  const message = data?.error ?? data?.detail;
  if (typeof message === 'string') return new Error(message);
  return new Error(`Search failed (${response.status})`);
}

function usePostJson() {
  const { authReady, authHeaders } = useAuthHeaders();
  // POST keeps the terms out of every URL, and so out of access logs.
  const post = async <T>(path: string, body: object): Promise<T> => {
    const response = await fetch(path, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-Seizu-Csrf': '1',
        ...authHeaders(),
      },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw await searchError(response);
    return (await response.json()) as T;
  };
  return { authReady, post };
}

/** Everything matching `query` that the current user may read; nothing while it is blank. */
export function useSearch(query: string) {
  const { authReady, post } = usePostJson();
  const trimmed = query.trim().slice(0, SEARCH_QUERY_MAX_CHARS);
  const active = trimmed.length > 0;
  const { data, loading, error } = useAsyncResource<SearchResponse | null>(
    active ? resourceKey(authReady, trimmed) : null,
    authReady && active
      ? () =>
          post<SearchResponse>('/api/v1/search', {
            query: trimmed,
            limit: SEARCH_LIMIT,
          })
      : null,
    null,
  );
  // Results of an earlier query stay in `data` while the next one loads.
  const current = data && data.query === trimmed ? data : null;
  return { response: active ? current : null, loading, error };
}

/** `value`, once it has stopped changing for `delayMs`. */
export function useDebouncedValue<T>(value: T, delayMs: number): T {
  const [settled, setSettled] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), delayMs);
    return () => clearTimeout(timer);
  }, [value, delayMs]);
  return settled;
}

/** Records whose names contain what has been typed, for autocomplete. */
export function useSearchSuggestions(text: string) {
  const { authReady, post } = usePostJson();
  const typed = text.trim().slice(0, SUGGEST_QUERY_MAX_CHARS);
  const settled = useDebouncedValue(typed, SUGGEST_DELAY_MS);
  const active = settled.length > 0;
  const { data, loading } = useAsyncResource<
    components['schemas']['SuggestResponse'] | null
  >(
    active ? resourceKey(authReady, settled) : null,
    authReady && active
      ? () =>
          post<components['schemas']['SuggestResponse']>(
            '/api/v1/search/suggest',
            { query: settled, limit: SUGGEST_LIMIT },
          )
      : null,
    null,
  );
  const current = data && data.query === settled ? data.suggestions : [];
  return {
    suggestions: typed && active ? current : [],
    loading: typed.length > 0 && (loading || settled !== typed),
  };
}
