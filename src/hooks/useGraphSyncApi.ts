import { useCallback, useState } from 'react';
import type { components } from 'src/api/openapi.generated';
import { useAuthHeaders } from 'src/hooks/useAuthHeaders';
import { resourceKey, useAsyncResource } from 'src/hooks/useAsyncResource';

export type GraphSyncDataset = components['schemas']['GraphSyncDatasetInfo'];
export type GraphSyncStatus = components['schemas']['GraphSyncStatus'];

async function responseError(response: Response): Promise<Error> {
  const data = (await response.json().catch(() => null)) as {
    error?: unknown;
    detail?: unknown;
  } | null;
  if (typeof data?.error === 'string') return new Error(data.error);
  if (typeof data?.detail === 'string') return new Error(data.detail);
  return new Error(`Graph sync request failed (${response.status})`);
}

export function useGraphSyncStatus(enabled: boolean) {
  const { authReady, authHeaders } = useAuthHeaders();
  const [revision, setRevision] = useState(0);
  const refresh = useCallback(() => setRevision((value) => value + 1), []);
  const { data, loading, error } = useAsyncResource<GraphSyncStatus | null>(
    enabled ? resourceKey(authReady, revision) : null,
    authReady && enabled
      ? async () => {
          const response = await fetch('/api/v1/graph-sync', {
            headers: authHeaders(),
          });
          if (!response.ok) throw await responseError(response);
          return (await response.json()) as GraphSyncStatus;
        }
      : null,
    null,
  );
  return { status: data, loading, error, refresh };
}

export function useGraphSyncMutations() {
  const { authHeaders } = useAuthHeaders();
  const request = useCallback(
    async (path: string, method: string, body?: unknown) => {
      const response = await fetch(path, {
        method,
        headers: {
          'Content-Type': 'application/json',
          'X-Seizu-Csrf': '1',
          ...authHeaders(),
        },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      if (!response.ok) throw await responseError(response);
      return (await response.json()) as GraphSyncDataset;
    },
    [authHeaders],
  );
  return {
    setEnabled: (
      dataset: string,
      enabled: boolean,
      acknowledgeExposure: boolean,
    ) =>
      request(
        `/api/v1/graph-sync/datasets/${encodeURIComponent(dataset)}`,
        'PUT',
        { enabled, acknowledge_exposure: acknowledgeExposure },
      ),
    reconcile: (dataset: string) =>
      request(
        `/api/v1/graph-sync/datasets/${encodeURIComponent(dataset)}/reconcile`,
        'POST',
      ),
  };
}
