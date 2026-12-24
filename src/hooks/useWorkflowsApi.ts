import { useCallback, useContext, useEffect, useState } from 'react';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import { resourceKey, useAsyncResource } from 'src/hooks/useAsyncResource';
import { ScheduleSpec } from 'src/scheduleSpec';

export interface WorkflowParameter {
  name: string;
  value: unknown;
}

export interface WorkflowActivity {
  type: string;
  input: string | null;
  output: string;
  parameters: Record<string, unknown>;
}

export interface WorkflowStage {
  activities: WorkflowActivity[];
}

export interface WorkflowWatchScan {
  grouptype?: string;
  syncedtype?: string;
  groupid?: string;
}

export interface WorkflowItem {
  workflow_id: string;
  name: string;
  stages: WorkflowStage[];
  trigger_workflows: string[];
  schedule: ScheduleSpec | null;
  watch_scans: WorkflowWatchScan[];
  enabled: boolean;
  current_version: number;
  created_at: string;
  updated_at: string;
  created_by: string;
  updated_by: string | null;
  last_run_status: string | null;
  last_run_at: string | null;
  last_errors: { timestamp: string; error: string }[];
  schedule_sync_status: 'synced' | 'pending' | 'error';
  schedule_sync_error: string | null;
  schedule_synced_at: string | null;
}

export interface WorkflowRequest {
  name: string;
  stages: WorkflowStage[];
  trigger_workflows: string[];
  schedule: ScheduleSpec | null;
  watch_scans: WorkflowWatchScan[];
  enabled: boolean;
  comment?: string | null;
}

export interface WorkflowVersion {
  workflow_id: string;
  name: string;
  stages: WorkflowStage[];
  trigger_workflows: string[];
  schedule: ScheduleSpec | null;
  watch_scans: WorkflowWatchScan[];
  enabled: boolean;
  version: number;
  created_at: string;
  created_by: string;
  comment: string | null;
}

export interface WorkflowRunSummary {
  workflow_id: string;
  run_id: string;
  workflow_name: string;
  status: string;
  start_time: string | null;
  close_time: string | null;
  history_length: number | null;
}

export interface WorkflowRunActivity {
  activity_id: string;
  activity_type: string;
  status: string;
  attempts: number;
  maximum_attempts: number | null;
  scheduled_at: string | null;
  started_at: string | null;
  closed_at: string | null;
  retry_state: string | null;
  failure: string | null;
  last_attempt_failure: string | null;
  input_preview: string | null;
  result_preview: string | null;
}

export interface WorkflowRunErrorItem {
  item: string | null;
  /** Null when every error of the group has the group's message. */
  message: string | null;
}

/** Errors of one activity that have the same cause. */
export interface WorkflowRunError {
  /** Null, with the position and output, for an error outside the stages. */
  stage: number | null;
  activity_position: number | null;
  activity_id: string | null;
  activity: string;
  output: string | null;
  reason: string | null;
  message: string | null;
  count: number;
  items: WorkflowRunErrorItem[];
}

export interface WorkflowRunDetail {
  workflow_id: string;
  run_id: string;
  workflow_name: string;
  status: string;
  start_time: string | null;
  close_time: string | null;
  failure: string | null;
  activities: WorkflowRunActivity[];
  errors: WorkflowRunError[];
  /** Every error, including the omitted and withheld ones. */
  error_count: number;
  errors_omitted: number;
  errors_withheld: number;
}

function headers(token: string | null): Record<string, string> {
  return token ? { Authorization: `Bearer ${token}` } : {};
}

const NO_WORKFLOWS: WorkflowItem[] = [];
const NO_VERSIONS: WorkflowVersion[] = [];

async function apiError(response: Response, fallback: string): Promise<Error> {
  try {
    const data = (await response.json()) as { error?: string; detail?: string };
    return new Error(data.error ?? data.detail ?? fallback);
  } catch {
    return new Error(fallback);
  }
}

export function useWorkflowsList(options: { poll?: boolean } = {}): {
  workflows: WorkflowItem[];
  loading: boolean;
  error: Error | null;
  refresh: () => void;
} {
  const { accessToken } = useContext(AuthContext);
  const { auth_required } = useContext(AuthConfigContext);
  // One keyed result rather than a list and an error kept in step by hand: a
  // poll that fails must not leave the previous poll's error on screen, and
  // scoping the error to the request that produced it does that without an
  // effect having to clear it on the way in.
  const [result, setResult] = useState<{
    key: string;
    workflows: WorkflowItem[];
    error: Error | null;
  } | null>(null);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((value) => value + 1), []);
  const requestKey = resourceKey('workflows', auth_required, accessToken, tick);

  useEffect(() => {
    if (auth_required && !accessToken) return undefined;
    const controller = new AbortController();
    let cancelled = false;
    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    fetch('/api/v1/workflows', {
      headers: headers(accessToken),
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok)
          throw await apiError(response, 'Failed to load workflows.');
        return response.json() as Promise<{ workflows: WorkflowItem[] }>;
      })
      .then((data) => {
        if (!cancelled)
          setResult({
            key: requestKey,
            workflows: data.workflows ?? [],
            error: null,
          });
      })
      .catch((reason: Error) => {
        if (cancelled || reason.name === 'AbortError') return;
        setResult((previous) => ({
          key: requestKey,
          workflows: previous ? previous.workflows : NO_WORKFLOWS,
          error: reason,
        }));
      })
      .finally(() => {
        if (cancelled) return;
        if (options.poll !== false) pollTimer = setTimeout(refresh, 5000);
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (pollTimer) clearTimeout(pollTimer);
    };
  }, [accessToken, auth_required, options.poll, refresh, requestKey]);

  return {
    workflows: result ? result.workflows : NO_WORKFLOWS,
    // A poll is not a load: `loading` is "nothing has arrived yet", so the
    // five-second refresh does not flash the list back to a spinner.
    loading: result === null,
    error: result !== null && result.key === requestKey ? result.error : null,
    refresh,
  };
}

export function useWorkflow(id: string | null): {
  workflow: WorkflowItem | null;
  loading: boolean;
  error: Error | null;
  refresh: () => void;
} {
  const { accessToken } = useContext(AuthContext);
  const { auth_required } = useContext(AuthConfigContext);
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((value) => value + 1), []);

  const {
    data: workflow,
    loading,
    error,
  } = useAsyncResource<WorkflowItem | null>(
    resourceKey('workflow', id, auth_required, accessToken, tick),
    !id || (auth_required && !accessToken)
      ? null
      : async () => {
          const response = await fetch(
            `/api/v1/workflows/${encodeURIComponent(id)}`,
            { headers: headers(accessToken) },
          );
          if (!response.ok)
            throw await apiError(response, 'Failed to load workflow.');
          return (await response.json()) as WorkflowItem;
        },
    null,
  );

  return { workflow, loading, error, refresh };
}

export function useWorkflowVersionsList(id: string | null): {
  versions: WorkflowVersion[];
  loading: boolean;
  error: Error | null;
} {
  const { accessToken } = useContext(AuthContext);
  const { auth_required } = useContext(AuthConfigContext);

  const {
    data: versions,
    loading,
    error,
  } = useAsyncResource<WorkflowVersion[]>(
    resourceKey('workflow-versions', id, auth_required, accessToken),
    !id || (auth_required && !accessToken)
      ? null
      : async () => {
          const response = await fetch(
            `/api/v1/workflows/${encodeURIComponent(id)}/versions`,
            { headers: headers(accessToken) },
          );
          if (!response.ok)
            throw await apiError(response, 'Failed to load workflow versions.');
          const data = (await response.json()) as {
            versions: WorkflowVersion[];
          };
          return data.versions ?? [];
        },
    NO_VERSIONS,
  );

  return { versions, loading, error };
}

export function useWorkflowRuns(id: string | null): {
  runs: WorkflowRunSummary[] | null;
  error: Error | null;
  refresh: () => void;
} {
  const { accessToken } = useContext(AuthContext);
  const { auth_required } = useContext(AuthConfigContext);
  const [result, setResult] = useState<{
    id: string | null;
    runs: WorkflowRunSummary[];
    error: Error | null;
  }>({ id: null, runs: [], error: null });
  const [tick, setTick] = useState(0);
  const refresh = useCallback(() => setTick((value) => value + 1), []);

  useEffect(() => {
    if (!id || (auth_required && !accessToken)) return undefined;
    const controller = new AbortController();
    let cancelled = false;
    let pollTimer: ReturnType<typeof setTimeout> | undefined;
    fetch(`/api/v1/workflows/${encodeURIComponent(id)}/runs`, {
      headers: headers(accessToken),
      signal: controller.signal,
    })
      .then(async (response) => {
        if (!response.ok)
          throw await apiError(response, 'Failed to load workflow runs.');
        return response.json() as Promise<{ runs: WorkflowRunSummary[] }>;
      })
      .then((data) => {
        if (cancelled) return;
        const next = data.runs ?? [];
        setResult({ id, runs: next, error: null });
        if (
          next.some((run) =>
            ['running', 'scheduled', 'waiting'].includes(run.status),
          )
        ) {
          pollTimer = setTimeout(refresh, 5000);
        }
      })
      .catch((reason: Error) => {
        if (!cancelled && reason.name !== 'AbortError')
          setResult({ id, runs: [], error: reason });
      });
    return () => {
      cancelled = true;
      controller.abort();
      if (pollTimer) clearTimeout(pollTimer);
    };
  }, [accessToken, auth_required, id, refresh, tick]);

  return {
    runs: result.id === id ? result.runs : null,
    error: result.id === id ? result.error : null,
    refresh,
  };
}

export function useWorkflowRunDetail(): (
  workflowId: string,
  temporalWorkflowId: string,
  runId: string,
) => Promise<WorkflowRunDetail> {
  const { accessToken } = useContext(AuthContext);
  return useCallback(
    async (workflowId, temporalWorkflowId, runId) => {
      const response = await fetch(
        `/api/v1/workflows/${encodeURIComponent(workflowId)}/runs/${encodeURIComponent(temporalWorkflowId)}/${encodeURIComponent(runId)}`,
        { headers: headers(accessToken) },
      );
      if (!response.ok)
        throw await apiError(response, 'Failed to load workflow run.');
      return response.json() as Promise<WorkflowRunDetail>;
    },
    [accessToken],
  );
}

export function useWorkflowMutations(): {
  createWorkflow: (request: WorkflowRequest) => Promise<WorkflowItem>;
  updateWorkflow: (
    id: string,
    request: WorkflowRequest,
  ) => Promise<WorkflowItem>;
  deleteWorkflow: (id: string) => Promise<void>;
  runWorkflow: (id: string) => Promise<void>;
  cancelWorkflowRun: (
    workflowId: string,
    temporalWorkflowId: string,
    runId: string,
  ) => Promise<void>;
} {
  const { accessToken } = useContext(AuthContext);
  const mutate = useCallback(
    async (
      url: string,
      method: string,
      body?: WorkflowRequest,
    ): Promise<Response> => {
      const response = await fetch(url, {
        method,
        headers: {
          ...headers(accessToken),
          ...(body ? { 'Content-Type': 'application/json' } : {}),
        },
        body: body ? JSON.stringify(body) : undefined,
      });
      if (!response.ok)
        throw await apiError(response, 'Workflow request failed.');
      return response;
    },
    [accessToken],
  );
  return {
    createWorkflow: async (request) =>
      (await mutate('/api/v1/workflows', 'POST', request)).json(),
    updateWorkflow: async (id, request) =>
      (
        await mutate(
          `/api/v1/workflows/${encodeURIComponent(id)}`,
          'PUT',
          request,
        )
      ).json(),
    deleteWorkflow: async (id) => {
      await mutate(`/api/v1/workflows/${encodeURIComponent(id)}`, 'DELETE');
    },
    runWorkflow: async (id) => {
      await mutate(`/api/v1/workflows/${encodeURIComponent(id)}/run`, 'POST');
    },
    cancelWorkflowRun: async (workflowId, temporalWorkflowId, runId) => {
      await mutate(
        `/api/v1/workflows/${encodeURIComponent(workflowId)}/runs/${encodeURIComponent(temporalWorkflowId)}/${encodeURIComponent(runId)}/cancel`,
        'POST',
      );
    },
  };
}
