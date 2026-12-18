import type { components } from 'src/api/openapi.generated';
import { useAuthHeaders } from 'src/hooks/useAuthHeaders';
import { resourceKey, useAsyncResource } from 'src/hooks/useAsyncResource';

export type ReportSearchResponse =
  components['schemas']['ReportSearchResponse'];
export type ReportSearchResult = components['schemas']['ReportSearchResult'];

/** The API's bound on one query (`SEARCH_QUERY_MAX_CHARS`). */
export const SEARCH_QUERY_MAX_CHARS = 500;
const SEARCH_LIMIT = 25;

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
            const params = new URLSearchParams({
              query: trimmed,
              limit: String(SEARCH_LIMIT),
            });
            const response = await fetch(`/api/v1/search/reports?${params}`, {
              headers: authHeaders(),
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
