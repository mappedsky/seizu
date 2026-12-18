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

/**
 * The server's own message for a failed search, which says whether it timed
 * out or the database failed and quotes no search terms; a generic one when
 * there is none.
 */
async function searchError(response: Response): Promise<Error> {
  const data = (await response.json().catch(() => null)) as {
    error?: unknown;
    detail?: unknown;
  } | null;
  const message = data?.error ?? data?.detail;
  if (typeof message === 'string' && message) return new Error(message);
  if (response.status === 503) {
    return new Error('Search is unavailable right now. Try again shortly.');
  }
  return new Error(`Search failed (${response.status})`);
}

function usePostJson() {
  const { authReady, authHeaders } = useAuthHeaders();
  // POST keeps the terms out of every URL, and so out of access logs.
  const post = async <T>(
    path: string,
    body: object,
    signal?: AbortSignal,
  ): Promise<T> => {
    const response = await fetch(path, {
      method: 'POST',
      signal,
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
      ? (signal) =>
          post<SearchResponse>(
            '/api/v1/search',
            { query: trimmed, limit: SEARCH_LIMIT },
            signal,
          )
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

/**
 * Whether `text` has a word with three letters or digits in a row, the least
 * the server suggests for (`resource_search.suggestible`).
 */
export function suggestible(text: string): boolean {
  return /[\p{L}\p{N}]{3}/u.test(text);
}

/**
 * Records whose names contain what has been typed, for autocomplete.
 *
 * Only while the text has settled: a keystroke clears the suggestions and
 * aborts their request at once, so nothing offered is for older text, and the
 * next request waits for typing to pause.
 */
export function useSearchSuggestions(text: string) {
  const { authReady, post } = usePostJson();
  const typed = text.trim().slice(0, SUGGEST_QUERY_MAX_CHARS);
  const settled = useDebouncedValue(typed, SUGGEST_DELAY_MS);
  const active = settled === typed && suggestible(settled);
  const { data, loading } = useAsyncResource<
    components['schemas']['SuggestResponse'] | null
  >(
    active ? resourceKey(authReady, settled) : null,
    authReady && active
      ? (signal) =>
          post<components['schemas']['SuggestResponse']>(
            '/api/v1/search/suggest',
            { query: settled, limit: SUGGEST_LIMIT },
            signal,
          )
      : null,
    null,
  );
  const current = data && data.query === settled ? data.suggestions : [];
  return {
    suggestions: active ? current : [],
    loading: suggestible(typed) && (loading || settled !== typed),
  };
}
