import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useNavigationType } from 'react-router-dom';
import { Box, Card, CardContent, Typography } from '@mui/material';
import ConstellationSpinner from 'src/components/ConstellationSpinner';
import CypherGraph from 'src/components/reports/CypherGraph';
import QueryComposer, {
  type AskFailure,
  type QueryComposerHandle,
  type QueryProvenance,
} from 'src/components/QueryComposer';
import QueryRunHistory from 'src/components/QueryRunHistory';
import QueryConsoleSchemaPanel from 'src/components/QueryConsoleSchemaPanel';
import { useFeature } from 'src/features.context';
import {
  type GeneratedQuery,
  useGenerateQuery,
  useQueryConsoleModels,
} from 'src/hooks/useGenerateQuery';
import type { ReasoningEffort } from 'src/hooks/useModelProfilesApi';
import { usePermissionState } from 'src/hooks/usePermissions';
import {
  useFetchHistoryItem,
  QueryHistoryItem,
  QueryHistoryThread,
} from 'src/hooks/useQueryHistory';
import { pageContentSx } from 'src/theme/layout';
import { useSidePanel } from 'src/hooks/useSidePanel';
import { uuidv7 } from 'src/utils/uuid';

interface RunState {
  key: number;
  /** Whether the History tab is open over the result. A new run closes it. */
  historyOpen?: boolean;
}

/** Exactly one thing is running: a typed query, or a stored history entry. */
type ConsoleRun =
  | ({ kind: 'query'; query: string; threadId: string } & RunState)
  | ({ kind: 'history'; historyId: string } & RunState);

const QUERY_CONSOLE_SCHEMA_PANEL_STORAGE_KEY =
  'seizu:query-console:schema-panel-open';
const QUERY_CONSOLE_MODEL_STORAGE_KEY = 'seizu:query-console:model';

/**
 * History state on every entry the console pushes itself, so the restore
 * effect can tell its own navigation from a link that arrives from elsewhere.
 */
const OWN_ENTRY = { queryConsole: true } as const;

function isOwnEntry(state: unknown): boolean {
  return (
    typeof state === 'object' &&
    state !== null &&
    (state as { queryConsole?: unknown }).queryConsole === true
  );
}

interface StoredModelPick {
  profileId: string;
  reasoningEffort: ReasoningEffort;
}

function readStored<T>(
  key: string,
  parse: (raw: string) => T | null,
): T | null {
  if (typeof window === 'undefined') return null;
  const raw = window.localStorage.getItem(key);
  if (raw === null) return null;
  try {
    return parse(raw);
  } catch {
    return null;
  }
}

/** "Accurate · low", or the model id when the deployment has no profiles. */
function answeredBy(result: GeneratedQuery): string | undefined {
  const source = result.profile_name || result.model_id;
  if (!source) return undefined;
  return result.reasoning_effort
    ? `${source} · ${result.reasoning_effort}`
    : source;
}

export default function QueryConsole() {
  const { hasPermission, loading: permissionsLoading } = usePermissionState();
  const navigate = useNavigate();
  const location = useLocation();
  const navigationType = useNavigationType();
  const fetchHistoryItem = useFetchHistoryItem();
  const generateQuery = useGenerateQuery();
  const generationEnabled = useFeature('query_generation');
  const [queryText, setQueryText] = useState('');
  const [questionText, setQuestionText] = useState('');
  const [modelChoice, setModelChoice] = useState<StoredModelPick | null>(() =>
    readStored(QUERY_CONSOLE_MODEL_STORAGE_KEY, (raw) => {
      const parsed = JSON.parse(raw) as Partial<StoredModelPick>;
      return parsed.profileId && parsed.reasoningEffort
        ? (parsed as StoredModelPick)
        : null;
    }),
  );
  const [generatingSince, setGeneratingSince] = useState<number | null>(null);
  const [note, setNote] = useState<QueryProvenance | null>(null);
  const [failure, setFailure] = useState<AskFailure | null>(null);
  // Only the latest question's answer may land; an earlier one that returns
  // late, or one that returns after the user ran something else, is dropped.
  const generationSeqRef = useRef(0);
  const generationAbortRef = useRef<AbortController | null>(null);
  // What this page is showing, and nothing else decides it. `location` is
  // deliberately absent from this: deriving the run from the address bar means
  // re-deriving it while our own navigate() is still settling, and a completed
  // query that publishes its URL then reads back as a request to run something,
  // which publishes again. The console re-ran one query 222 times that way.
  const [run, setRun] = useState<ConsoleRun | null>(null);
  // The query every run is recorded under until another is started or opened.
  // Named here rather than by the server so a second run made before the first
  // has answered still joins it (STO-023).
  const [threadId, setThreadId] = useState(() => uuidv7());
  const threadIdRef = useRef(threadId);
  threadIdRef.current = threadId;
  // The history entry the restore below last acted on. Never cleared on read,
  // so StrictMode's second pass of the effect repeats no work (UI-005).
  const handledEntryRef = useRef<string | null>(null);

  const [schemaPanelOpen, setSchemaPanelOpen] = useState(() => {
    if (typeof window === 'undefined') return true;
    const storedValue = window.localStorage.getItem(
      QUERY_CONSOLE_SCHEMA_PANEL_STORAGE_KEY,
    );
    return storedValue === null ? true : storedValue === 'true';
  });
  const schemaPanel = useSidePanel(schemaPanelOpen, setSchemaPanelOpen);
  const { dismiss: dismissSchemaPanel, setOpen: setSchemaPanelShown } =
    schemaPanel;
  const [historyRefreshTrigger, setHistoryRefreshTrigger] = useState(0);

  // The history entry being fetched to restore, which holds back Run and Ask:
  // until it lands there is no telling which query they would add to.
  const restoringRef = useRef<string | null>(null);
  const [restoring, setRestoring] = useState(false);
  const endRestore = useCallback(() => {
    restoringRef.current = null;
    setRestoring(false);
  }, []);

  const handleQueryComplete = useCallback(
    (historyId: string | null) => {
      // Null for a re-executed history entry, which creates no new record and
      // so has nothing to publish.
      if (!historyId) return;
      setHistoryRefreshTrigger((n) => n + 1);
      navigate(`?h=${historyId}`, { state: OWN_ENTRY });
    },
    [navigate],
  );

  const submittedQuery = run?.kind === 'query' ? run.query : undefined;
  const submittedHistoryId =
    run?.kind === 'history' ? run.historyId : undefined;
  const runKey = run?.key ?? 0;

  const queryTextRef = useRef(queryText);
  queryTextRef.current = queryText;

  /** Abort any generation in flight; its answer will be ignored if it lands. */
  const cancelGeneration = useCallback(() => {
    generationSeqRef.current += 1;
    generationAbortRef.current?.abort();
    generationAbortRef.current = null;
  }, []);

  /** Drop any generation in flight, and what the last one failed with. */
  const stopGenerating = useCallback(() => {
    cancelGeneration();
    setGeneratingSince(null);
    setFailure(null);
  }, [cancelGeneration]);

  // The address bar is an *input* only for an entry this page did not push: a
  // back/forward, a link opened cold, or one followed from another page. That
  // is a change in an external system (the history stack) rather than a value
  // this render could derive, so it is read here and acted on once per entry
  // -- the narrow case UI-003 leaves to an effect (UI-005).
  useEffect(() => {
    if (handledEntryRef.current === location.key) return undefined;
    handledEntryRef.current = location.key;
    // The page's own navigate(): it already shows what the URL names.
    if (navigationType !== 'POP' && isOwnEntry(location.state)) {
      return undefined;
    }

    const entry = location.key;
    const historyId = new URLSearchParams(location.search).get('h');
    // The one place this page writes state from an effect, because the
    // history stack is an external system rather than something this render
    // can derive -- the carve-out UI-003 names, recorded as UI-005. Moving
    // through history also drops a generation in flight, or its answer would
    // land and push a new entry over the one just reached.
    cancelGeneration();
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setGeneratingSince(null);
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setFailure(null);
    // An unsent question would lock the query being opened.
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setQuestionText('');
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setNote(null);
    // Until the entry names its own query, a run belongs to none already here.
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setThreadId(uuidv7());
    restoringRef.current = historyId ? entry : null;
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setRestoring(historyId !== null);
    if (!historyId) {
      // Back to the console before anything ran: an empty editor, no result.
      // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
      setRun(null);
      // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
      setQueryText('');
      return undefined;
    }
    // eslint-disable-next-line @eslint-react/set-state-in-effect -- see UI-005
    setRun((previous) => ({
      kind: 'history',
      historyId,
      key: (previous?.key ?? 0) + 1,
    }));
    void fetchHistoryItem(historyId).then((item) => {
      // Stale only once the page has moved to another entry, or another query
      // was started or opened on this one. Not a cleanup flag: StrictMode's re-run returns early above, so a flag set by the
      // first run's cleanup would drop the only fetch there is.
      if (restoringRef.current !== entry) return;
      endRestore();
      if (!item) return;
      setQueryText(item.query);
      if (item.thread_id) setThreadId(item.thread_id);
      if (item.prompt) {
        setNote({ historyId, prompt: item.prompt, severity: 'info' });
      }
    });
    return undefined;
    // `fetchHistoryItem` resolves null until there is a token, so the editor
    // text needs no gate of its own here.
  }, [
    location.key,
    location.search,
    location.state,
    navigationType,
    fetchHistoryItem,
    cancelGeneration,
    endRestore,
  ]);

  // Leaving the page drops a generation in flight, or its answer would land
  // and navigate() the user back here.
  useEffect(() => cancelGeneration, [cancelGeneration]);

  const handleRun = useCallback(() => {
    const trimmed = queryTextRef.current.trim();
    if (!trimmed || restoringRef.current) return;
    stopGenerating();
    // The query being run is the user's own now, so the question it may have
    // come from no longer describes it.
    setNote(null);
    setRun((previous) => ({
      kind: 'query',
      query: trimmed,
      threadId: threadIdRef.current,
      key: (previous?.key ?? 0) + 1,
    }));
  }, []);

  const questionTextRef = useRef(questionText);
  questionTextRef.current = questionText;

  const modelPickRef = useRef<StoredModelPick | null>(null);

  /** Turn the question into a query, put it in the editor, and run it if it validated. */
  const handleGenerate = useCallback(async () => {
    const question = questionTextRef.current.trim();
    if (!question || restoringRef.current) return;
    stopGenerating();
    const seq = generationSeqRef.current;
    const controller = new AbortController();
    generationAbortRef.current = controller;
    setGeneratingSince(performance.now());
    const pick = modelPickRef.current;
    const outcome = await generateQuery(question, {
      currentQuery: queryTextRef.current,
      threadId: threadIdRef.current,
      modelProfileId: pick?.profileId,
      reasoningEffort: pick?.reasoningEffort,
      signal: controller.signal,
    });
    if (seq !== generationSeqRef.current) return;
    generationAbortRef.current = null;
    setGeneratingSince(null);

    if (!outcome.ok) {
      setFailure({ problems: [outcome.error] });
      return;
    }

    const { result } = outcome;
    if (!result.query) {
      setFailure({
        explanation: result.explanation,
        problems: result.errors.length
          ? result.errors
          : ['No query was generated.'],
      });
      return;
    }

    const by = answeredBy(result);
    setQueryText(result.query);
    // The question now lives above the query it produced; the field is left
    // empty for the next one.
    setQuestionText('');
    if (result.errors.length) {
      // Shown for editing, not run: the validator would only refuse it again.
      setNote({
        historyId: null,
        prompt: question,
        answeredBy: by,
        explanation: result.explanation,
        problems: result.errors,
        severity: 'warning',
      });
      return;
    }

    setNote({
      historyId: result.history_id,
      prompt: question,
      answeredBy: by,
      explanation: result.explanation,
      problems: result.warnings.length ? result.warnings : undefined,
      severity: 'info',
    });
    if (result.history_id) {
      // Already recorded with its question, so it runs by id and adds no
      // second, prompt-less history entry.
      const historyId = result.history_id;
      setHistoryRefreshTrigger((n) => n + 1);
      setRun((previous) => ({
        kind: 'history',
        historyId,
        key: (previous?.key ?? 0) + 1,
      }));
      navigate(`?h=${historyId}`, { state: OWN_ENTRY });
    } else {
      setRun((previous) => ({
        kind: 'query',
        query: result.query,
        threadId: threadIdRef.current,
        key: (previous?.key ?? 0) + 1,
      }));
    }
  }, [generateQuery, navigate, stopGenerating]);

  /** Start a new query from the schema browser and run it immediately. */
  const handleQuerySelect = useCallback(
    (query: string) => {
      endRestore();
      stopGenerating();
      setNote(null);
      setQuestionText('');
      setQueryText(query);
      const newThreadId = uuidv7();
      setThreadId(newThreadId);
      setRun((previous) => ({
        kind: 'query',
        query,
        threadId: newThreadId,
        key: (previous?.key ?? 0) + 1,
      }));
      dismissSchemaPanel();
    },
    [dismissSchemaPanel, endRestore, stopGenerating],
  );

  /** Load a query from history into the editor and re-execute by history ID. */
  const handleHistorySelect = useCallback(
    (item: QueryHistoryItem) => {
      endRestore();
      stopGenerating();
      // An unsent question would lock the query being opened.
      setQuestionText('');
      setQueryText(item.query);
      setThreadId(item.thread_id ?? uuidv7());
      setNote(
        item.prompt
          ? {
              historyId: item.history_id,
              prompt: item.prompt,
              severity: 'info',
            }
          : null,
      );
      setRun((previous) => ({
        kind: 'history',
        historyId: item.history_id,
        key: (previous?.key ?? 0) + 1,
      }));
      navigate(`?h=${item.history_id}`, { state: OWN_ENTRY });
      dismissSchemaPanel();
    },
    [navigate, dismissSchemaPanel, endRestore, stopGenerating],
  );

  const setHistoryOpen = useCallback((open: boolean) => {
    setRun((previous) => previous && { ...previous, historyOpen: open });
  }, []);

  /** Open the History tab on a query, bringing it on screen if it is not. */
  const handleShowRuns = useCallback(
    (thread: QueryHistoryThread) => {
      if (runKey > 0 && thread.thread_id === threadId) {
        setHistoryOpen(true);
        dismissSchemaPanel();
        return;
      }
      handleHistorySelect(thread.latest);
      setHistoryOpen(true);
    },
    [dismissSchemaPanel, handleHistorySelect, runKey, setHistoryOpen, threadId],
  );

  const activeHistoryId = new URLSearchParams(location.search).get('h');
  const canReadHistory = hasPermission('query_history:read');
  const historyOpen = run?.historyOpen ?? false;
  // Kept stable: the result panel is memoized against typing in the box below.
  const historyTab = useMemo(
    () =>
      canReadHistory
        ? {
            open: historyOpen,
            onOpenChange: setHistoryOpen,
            content: (
              <QueryRunHistory
                // A run added while it is open starts the list afresh.
                key={`${threadId}:${historyRefreshTrigger}`}
                threadId={threadId}
                activeHistoryId={activeHistoryId}
                onSelect={handleHistorySelect}
              />
            ),
          }
        : undefined,
    [
      activeHistoryId,
      canReadHistory,
      handleHistorySelect,
      historyRefreshTrigger,
      historyOpen,
      setHistoryOpen,
      threadId,
    ],
  );

  const composerRef = useRef<QueryComposerHandle | null>(null);

  /** Start from scratch: empty editor and question, no result, no `?h=`. */
  const handleNewQuery = useCallback(() => {
    endRestore();
    stopGenerating();
    setQueryText('');
    setQuestionText('');
    setNote(null);
    setRun(null);
    setThreadId(uuidv7());
    if (location.search) {
      navigate({ search: '' }, { state: OWN_ENTRY });
    }
    dismissSchemaPanel();
    composerRef.current?.focus();
  }, [
    dismissSchemaPanel,
    endRestore,
    location.search,
    navigate,
    stopGenerating,
  ]);

  const handleModelChange = useCallback(
    (profileId: string, reasoningEffort: ReasoningEffort) => {
      const next = { profileId, reasoningEffort };
      setModelChoice(next);
      window.localStorage.setItem(
        QUERY_CONSOLE_MODEL_STORAGE_KEY,
        JSON.stringify(next),
      );
    },
    [],
  );

  const handleSchemaPanelToggle = useCallback(
    (tab?: 'schema' | 'history') => {
      if (tab) {
        setSchemaPanelShown(true);
        return;
      }
      setSchemaPanelShown((value) => !value);
    },
    [setSchemaPanelShown],
  );

  useEffect(() => {
    window.localStorage.setItem(
      QUERY_CONSOLE_SCHEMA_PANEL_STORAGE_KEY,
      String(schemaPanelOpen),
    );
  }, [schemaPanelOpen]);

  const generationAllowed = generationEnabled && hasPermission('chat:use');
  // Which profiles and levels the profiles enable for the console; with no
  // profiles at all the deployment's own settings apply and there is nothing
  // to pick.
  const { options: consoleModels } = useQueryConsoleModels(generationAllowed);
  const canGenerate = generationAllowed && consoleModels.available;
  const visibleNote =
    note &&
    (note.historyId === null ||
      (run?.kind === 'history' && run.historyId === note.historyId))
      ? note
      : null;

  const modelProfiles = consoleModels.profiles;
  const storedProfile = modelChoice
    ? modelProfiles.find((item) => item.profile_id === modelChoice.profileId)
    : undefined;
  const pickedProfile =
    storedProfile ??
    modelProfiles.find(
      (item) => item.profile_id === consoleModels.default_profile_id,
    );
  // A remembered level the profile no longer offers falls back to its default.
  const pickedEffort: ReasoningEffort | '' = pickedProfile
    ? storedProfile &&
      modelChoice &&
      storedProfile.reasoning_efforts.includes(modelChoice.reasoningEffort)
      ? modelChoice.reasoningEffort
      : pickedProfile.default_reasoning_effort
    : '';
  modelPickRef.current =
    pickedProfile && pickedEffort
      ? { profileId: pickedProfile.profile_id, reasoningEffort: pickedEffort }
      : null;
  // One profile at one level is not a choice: the picker stays out of the way.
  const choiceCount = modelProfiles.reduce(
    (count, item) => count + item.reasoning_efforts.length,
    0,
  );

  if (permissionsLoading) {
    return (
      <Box sx={{ display: 'flex', justifyContent: 'center', p: 4 }}>
        <ConstellationSpinner size={48} />
      </Box>
    );
  }

  if (!hasPermission('query:execute')) {
    return (
      <Box sx={pageContentSx}>
        <Typography>You do not have access to the query console.</Typography>
      </Box>
    );
  }

  return (
    <Box
      sx={{ display: 'flex', height: 'calc(100vh - 64px)', overflow: 'hidden' }}
    >
      {/* Side panel (schema / history) */}
      <QueryConsoleSchemaPanel
        open={schemaPanel.open}
        overlay={schemaPanel.overlay}
        onToggle={handleSchemaPanelToggle}
        onQuerySelect={handleQuerySelect}
        onHistorySelect={handleHistorySelect}
        onShowRuns={handleShowRuns}
        onNewQuery={handleNewQuery}
        historyRefreshTrigger={historyRefreshTrigger}
        activeThreadId={threadId}
        activeHistoryId={activeHistoryId}
      />

      {/* Main content */}
      <Box
        sx={{
          flex: 1,
          display: 'flex',
          flexDirection: 'column',
          ...pageContentSx,
          boxSizing: 'border-box',
          minWidth: 0,
          overflow: 'hidden',
        }}
      >
        {/* Graph panel */}
        <Box sx={{ flex: 1, minHeight: 0, overflow: 'hidden' }}>
          {submittedQuery || submittedHistoryId ? (
            <CypherGraph
              cypher={submittedHistoryId ? undefined : submittedQuery}
              queryHistoryId={submittedHistoryId}
              queryThreadId={run?.kind === 'query' ? run.threadId : undefined}
              fillHeight
              refreshKey={runKey}
              onQueryComplete={handleQueryComplete}
              historyTab={historyTab}
            />
          ) : (
            <Card
              sx={{
                height: '100%',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <CardContent>
                <Typography
                  variant="body2"
                  color="text.secondary"
                  align="center"
                >
                  Run a query below to visualize the graph.
                </Typography>
              </CardContent>
            </Card>
          )}
        </Box>

        <QueryComposer
          ref={composerRef}
          submitDisabled={restoring}
          canGenerate={canGenerate}
          queryText={queryText}
          onQueryTextChange={setQueryText}
          onRun={handleRun}
          questionText={questionText}
          onQuestionTextChange={setQuestionText}
          onGenerate={() => void handleGenerate()}
          onCancelGenerate={stopGenerating}
          generatingSince={generatingSince}
          provenance={visibleNote}
          failure={failure}
          modelPick={
            choiceCount > 1
              ? {
                  profiles: modelProfiles.map((item) => ({
                    ...item,
                    is_default:
                      item.profile_id === consoleModels.default_profile_id,
                  })),
                  profileId: pickedProfile?.profile_id ?? '',
                  reasoningEffort: pickedEffort,
                  onChange: handleModelChange,
                }
              : null
          }
        />
      </Box>
    </Box>
  );
}
