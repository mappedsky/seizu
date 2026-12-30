import {
  act,
  fireEvent,
  render,
  screen,
  cleanup,
  waitFor,
} from '@testing-library/react';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import {
  BrowserRouter,
  MemoryRouter,
  type NavigateFunction,
  useLocation,
  useNavigate,
} from 'react-router-dom';
import QueryConsole from 'src/pages/QueryConsole';
import { AuthConfigContext } from 'src/authConfig.context';
import { FeaturesContext } from 'src/features.context';
import * as usePermissionsModule from 'src/hooks/usePermissions';
import * as schemaPanelModule from 'src/components/QueryConsoleSchemaPanel';
import * as cypherGraphModule from 'src/components/reports/CypherGraph';
import * as generateQueryApi from 'src/hooks/useGenerateQuery';
import type {
  QueryHistoryItem,
  QueryHistoryThread,
} from 'src/hooks/useQueryHistory';
import * as historyApi from 'src/hooks/useQueryHistory';
import type { HistoryTab } from 'src/components/reports/CypherGraph';
import type { QueryConsoleModelOptions } from 'src/hooks/useGenerateQuery';

// Module mocks outlive their file when specs share a process, so the real
// exports are kept to put back at the end.
const realPermissions = { ...usePermissionsModule };
const realSchemaPanel = { ...schemaPanelModule };
const realCypherGraph = { ...cypherGraphModule };
afterAll(() => {
  jest.mock('src/hooks/usePermissions', () => realPermissions);
  jest.mock('src/components/QueryConsoleSchemaPanel', () => realSchemaPanel);
  jest.mock('src/components/reports/CypherGraph', () => realCypherGraph);
});

interface PanelProps {
  onNewQuery: () => void;
  onShowRuns: (thread: QueryHistoryThread) => void;
  open: boolean;
  onToggle: (tab?: 'schema' | 'history') => void;
  onQuerySelect: (query: string) => void;
  onHistorySelect: (item: QueryHistoryItem) => void;
  activeThreadId?: string;
}

function panelProps(): PanelProps {
  return mockSchemaPanel.mock.calls.at(-1)![0];
}

const mockSchemaPanel = jest.fn(({ open, onToggle }: PanelProps) => (
  <div>
    <div data-testid="schema-panel" data-open={String(open)} />
    <button type="button" onClick={() => onToggle()}>
      Toggle schema
    </button>
  </div>
));

jest.mock('src/hooks/usePermissions', () => ({
  usePermissionState: jest.fn(),
}));

jest.mock('src/components/QueryConsoleSchemaPanel', () => ({
  __esModule: true,
  default: (props: PanelProps) => mockSchemaPanel(props),
}));

interface GraphProps {
  cypher?: string;
  queryHistoryId?: string;
  queryThreadId?: string;
  refreshKey?: number;
  onQueryComplete?: (historyId: string | null) => void;
  historyTab?: HistoryTab;
}

// Records what the console asked for on every render, and lets a test finish a
// query the way the real panel does.
const graphRenders: GraphProps[] = [];
let latestGraphProps: GraphProps | null = null;

jest.mock('src/components/reports/CypherGraph', () => ({
  __esModule: true,
  default: (props: GraphProps) => {
    graphRenders.push(props);
    latestGraphProps = props;
    return <div data-testid="cypher-graph" />;
  },
}));

const mockUsePermissionState =
  usePermissionsModule.usePermissionState as jest.MockedFunction<
    typeof usePermissionsModule.usePermissionState
  >;
const theme = createTheme();

// The address bar as the console last left it, and a way to press Back.
let currentSearch = '';
let probeNavigate: NavigateFunction | null = null;
function LocationProbe() {
  currentSearch = useLocation().search;
  probeNavigate = useNavigate();
  return null;
}

function Wrapper({ children }: { children: React.ReactNode }) {
  return (
    <MemoryRouter>
      <ThemeProvider theme={theme}>{children}</ThemeProvider>
      <LocationProbe />
    </MemoryRouter>
  );
}

describe('QueryConsole', () => {
  beforeEach(() => {
    jest.clearAllMocks();
    window.localStorage.clear();
    graphRenders.length = 0;
    latestGraphProps = null;
  });

  afterEach(cleanup);

  it.each([
    ['Ctrl+Enter', { ctrlKey: true }],
    ['Cmd+Enter', { metaKey: true }],
  ])('runs the query on %s and keeps Enter for a new line', (_, modifier) => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    const editor = screen.getByRole('textbox', { name: 'Cypher query' });
    fireEvent.change(editor, { target: { value: 'MATCH (n) RETURN n' } });
    fireEvent.keyDown(editor, { key: 'Enter' });
    expect(latestGraphProps).toBeNull();

    fireEvent.keyDown(editor, { key: 'Enter', ...modifier });
    expect(latestGraphProps?.cypher).toBe('MATCH (n) RETURN n');
  });

  // Publishing the result's URL must not read back as someone navigating to it.
  // It did: `navigate` reaches the router a commit after the state set beside
  // it, and the console treated that window as a restore -- re-running as a
  // history query, publishing again, and never settling.
  it('does not re-run when it publishes the finished query to the URL', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    fireEvent.change(screen.getByRole('textbox', { name: 'Cypher query' }), {
      target: { value: 'MATCH (n) RETURN n' },
    });
    fireEvent.click(screen.getByRole('button', { name: /run/i }));

    await waitFor(() =>
      expect(latestGraphProps?.cypher).toBe('MATCH (n) RETURN n'),
    );

    // The panel finishes and hands back the history record it created.
    graphRenders.length = 0;
    await act(async () => {
      latestGraphProps!.onQueryComplete!('history-1');
    });

    expect(latestGraphProps!.cypher).toBe('MATCH (n) RETURN n');
    expect(latestGraphProps!.queryHistoryId).toBeUndefined();
    // Nothing after publishing the URL may ask for the run as a history entry.
    expect(
      graphRenders.some((render) => render.queryHistoryId !== undefined),
    ).toBe(false);
  });

  it('opens the History tab on a query, until something else is run', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) =>
        ['query:execute', 'query_history:read'].includes(permission),
      loading: false,
      currentUser: null,
    });
    render(<QueryConsole />, { wrapper: Wrapper });
    const latest = {
      history_id: 'h9',
      user_id: 'u',
      query: 'RETURN 9',
      executed_at: '2024-01-01T00:00:00Z',
      thread_id: 't9',
    };
    const thread = {
      thread_id: 't9',
      user_id: 'u',
      title: 'Nine',
      created_at: latest.executed_at,
      updated_at: latest.executed_at,
      entry_count: 9,
      latest,
    };

    // Not on screen yet, so its latest run is brought up with it.
    act(() => panelProps().onShowRuns(thread));
    await waitFor(() => expect(latestGraphProps?.queryHistoryId).toBe('h9'));
    expect(latestGraphProps?.historyTab?.open).toBe(true);

    // Already on screen: the tab opens without running anything.
    act(() => latestGraphProps!.historyTab!.onOpenChange(false));
    expect(latestGraphProps?.historyTab?.open).toBe(false);
    const key = latestGraphProps?.refreshKey;
    act(() => panelProps().onShowRuns(thread));
    expect(latestGraphProps?.historyTab?.open).toBe(true);
    expect(latestGraphProps?.refreshKey).toBe(key);

    const editor = screen.getByRole('textbox', { name: 'Cypher query' });
    fireEvent.change(editor, { target: { value: 'RETURN 10' } });
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
    expect(latestGraphProps?.cypher).toBe('RETURN 10');
    expect(latestGraphProps?.historyTab?.open).toBe(false);

    // Starting over counts runs afresh, which must not reopen the tab.
    act(() => panelProps().onNewQuery());
    act(() => panelProps().onShowRuns(thread));
    act(() => panelProps().onNewQuery());
    fireEvent.change(editor, { target: { value: 'RETURN 11' } });
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
    expect(latestGraphProps?.cypher).toBe('RETURN 11');
    expect(latestGraphProps?.historyTab?.open).toBe(false);
  });

  describe('while a history link is still loading', () => {
    const item = {
      history_id: 'h1',
      user_id: 'u',
      query: 'RETURN 1',
      executed_at: '2024-01-01T00:00:00Z',
      thread_id: 'saved-thread',
    };
    let land: (value: QueryHistoryItem | null) => void;
    let spy: jest.SpyInstance;

    beforeEach(() => {
      const pending = new Promise<QueryHistoryItem | null>((resolve) => {
        land = resolve;
      });
      const fetchItem = () => pending;
      spy = jest
        .spyOn(historyApi, 'useFetchHistoryItem')
        .mockReturnValue(fetchItem);
      mockUsePermissionState.mockReturnValue({
        hasPermission: (permission: string) => permission === 'query:execute',
        loading: false,
        currentUser: null,
      });
      render(
        <MemoryRouter initialEntries={['/?h=h1']}>
          <ThemeProvider theme={theme}>
            <QueryConsole />
          </ThemeProvider>
        </MemoryRouter>,
      );
    });
    afterEach(() => spy.mockRestore());

    const edit = (query: string) =>
      fireEvent.change(screen.getByRole('textbox', { name: 'Cypher query' }), {
        target: { value: query },
      });
    const runButton = () => screen.getByRole('button', { name: 'Run query' });
    const submit = () =>
      fireEvent.keyDown(screen.getByRole('textbox', { name: 'Cypher query' }), {
        key: 'Enter',
        ctrlKey: true,
      });

    it('holds back a run until its query is known', async () => {
      edit('RETURN 2');
      expect(runButton()).toBeDisabled();
      submit();
      expect(latestGraphProps?.cypher).toBeUndefined();

      await act(async () => land(item));
      expect(runButton()).toBeEnabled();
      edit('RETURN 2');
      submit();
      expect(latestGraphProps?.queryThreadId).toBe('saved-thread');
    });

    it('lets go when the entry cannot be loaded', async () => {
      await act(async () => land(null));
      edit('RETURN 2');
      expect(runButton()).toBeEnabled();
    });

    it('drops the entry when a schema query is started instead', async () => {
      act(() => panelProps().onQuerySelect('MATCH (n:CVE) RETURN n'));
      const started = latestGraphProps?.queryThreadId;
      await act(async () => land(item));
      expect(screen.getByRole('textbox', { name: 'Cypher query' })).toHaveValue(
        'MATCH (n:CVE) RETURN n',
      );
      submit();
      expect(latestGraphProps?.queryThreadId).toBe(started);
    });

    it('drops the entry when a new query is started instead', async () => {
      act(() => panelProps().onNewQuery());
      await act(async () => land(item));
      expect(screen.getByRole('textbox', { name: 'Cypher query' })).toHaveValue(
        '',
      );
      edit('RETURN 3');
      submit();
      expect(latestGraphProps?.queryThreadId).not.toBe('saved-thread');
    });
  });

  it('records runs under one query until another is started or opened', () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });
    render(<QueryConsole />, { wrapper: Wrapper });
    const typeAndRun = (query: string) => {
      const editor = screen.getByRole('textbox', { name: 'Cypher query' });
      fireEvent.change(editor, { target: { value: query } });
      fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
      expect(latestGraphProps?.cypher).toBe(query);
      return latestGraphProps?.queryThreadId;
    };

    const first = typeAndRun('RETURN 1');
    expect(first).toBeTruthy();
    // The first has not answered yet, and the second still joins it.
    expect(typeAndRun('RETURN 2')).toBe(first);

    act(() => panelProps().onNewQuery());
    const second = typeAndRun('RETURN 3');
    expect(second).not.toBe(first);

    // The schema browser's queries are new ones too.
    act(() => panelProps().onQuerySelect('RETURN 4'));
    const third = latestGraphProps?.queryThreadId;
    expect([first, second]).not.toContain(third);

    act(() =>
      panelProps().onHistorySelect({
        history_id: 'h1',
        user_id: 'u1',
        query: 'RETURN 1',
        executed_at: '2026-01-01T00:00:00Z',
        thread_id: first,
      }),
    );
    expect(latestGraphProps?.queryHistoryId).toBe('h1');
    expect(panelProps().activeThreadId).toBe(first);
    expect(typeAndRun('RETURN 5')).toBe(first);
  });

  it('continues the query a cold URL belongs to', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });
    const fetchSpy = jest.spyOn(global, 'fetch').mockImplementation(() =>
      Promise.resolve(
        new Response(
          JSON.stringify({
            history_id: 'history-9',
            user_id: 'u1',
            query: 'RETURN 9',
            executed_at: '2026-01-01T00:00:00Z',
            thread_id: 'thread-9',
          }),
        ),
      ),
    );
    try {
      render(
        <AuthConfigContext
          value={{ auth_required: false, oidc: null, loaded: true }}
        >
          <QueryConsole />
        </AuthConfigContext>,
        {
          wrapper: ({ children }: { children: React.ReactNode }) => (
            <MemoryRouter initialEntries={['/app/query-console?h=history-9']}>
              <ThemeProvider theme={theme}>{children}</ThemeProvider>
            </MemoryRouter>
          ),
        },
      );
      await waitFor(() => expect(panelProps().activeThreadId).toBe('thread-9'));
      fireEvent.keyDown(screen.getByRole('textbox', { name: 'Cypher query' }), {
        key: 'Enter',
        ctrlKey: true,
      });
      expect(latestGraphProps?.queryThreadId).toBe('thread-9');
    } finally {
      fetchSpy.mockRestore();
    }
  });

  it('runs the history entry a cold URL names', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        <MemoryRouter initialEntries={['/app/query-console?h=history-9']}>
          <ThemeProvider theme={theme}>{children}</ThemeProvider>
        </MemoryRouter>
      ),
    });

    await waitFor(() =>
      expect(latestGraphProps?.queryHistoryId).toBe('history-9'),
    );
    expect(latestGraphProps!.cypher).toBeUndefined();
  });

  // Every `?h=` the console published used to be ignored for good, so Back and
  // Forward changed the address bar and nothing else (#430).
  it('follows back and forward between queries it published', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    async function runAndPublish(query: string, historyId: string) {
      fireEvent.change(screen.getByRole('textbox', { name: 'Cypher query' }), {
        target: { value: query },
      });
      fireEvent.click(screen.getByRole('button', { name: /run/i }));
      await waitFor(() => expect(latestGraphProps?.cypher).toBe(query));
      await act(async () => {
        latestGraphProps!.onQueryComplete!(historyId);
      });
      await waitFor(() => expect(currentSearch).toBe(`?h=${historyId}`));
    }

    await runAndPublish('MATCH (a) RETURN a', 'history-a');
    await runAndPublish('MATCH (b) RETURN b', 'history-b');

    act(() => {
      void probeNavigate!(-1);
    });
    await waitFor(() => expect(currentSearch).toBe('?h=history-a'));
    await waitFor(() =>
      expect(latestGraphProps?.queryHistoryId).toBe('history-a'),
    );
    expect(latestGraphProps!.cypher).toBeUndefined();

    act(() => {
      void probeNavigate!(1);
    });
    await waitFor(() =>
      expect(latestGraphProps?.queryHistoryId).toBe('history-b'),
    );

    // Back past the first query is the console before anything ran.
    act(() => {
      void probeNavigate!(-2);
    });
    await waitFor(() => expect(currentSearch).toBe(''));
    await waitFor(() =>
      expect(
        screen.getByText('Run a query below to visualize the graph.'),
      ).toBeTruthy(),
    );
    expect(
      (
        screen.getByRole('textbox', {
          name: 'Cypher query',
        }) as HTMLTextAreaElement
      ).value,
    ).toBe('');
  });

  // The loop this reproduces needs a real history stack: `navigate` reaches the
  // router through its history listener, a commit after the state set beside
  // it, and MemoryRouter applies both together. Under BrowserRouter the two
  // land apart, which is the window the console used to misread as a restore.
  it('does not re-run itself after publishing the finished query to the URL', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });
    window.history.replaceState({}, '', '/app/query-console');

    render(<QueryConsole />, {
      wrapper: ({ children }: { children: React.ReactNode }) => (
        <BrowserRouter>
          <ThemeProvider theme={theme}>{children}</ThemeProvider>
        </BrowserRouter>
      ),
    });

    fireEvent.change(screen.getByRole('textbox', { name: 'Cypher query' }), {
      target: { value: 'MATCH (n) RETURN n' },
    });
    fireEvent.click(screen.getByRole('button', { name: /run/i }));
    await waitFor(() =>
      expect(latestGraphProps?.cypher).toBe('MATCH (n) RETURN n'),
    );

    // Finish the query the way the panel does, then let every pending commit
    // settle. Nothing may ask for a run again.
    graphRenders.length = 0;
    await act(async () => {
      latestGraphProps!.onQueryComplete!('history-1');
      await Promise.resolve();
    });
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 20));
    });

    expect(
      graphRenders.filter((entry) => entry.queryHistoryId !== undefined),
    ).toEqual([]);
    expect(latestGraphProps!.cypher).toBe('MATCH (n) RETURN n');

    // The browser's own Back button restores the empty console.
    await act(async () => {
      window.history.back();
      await new Promise((resolve) => setTimeout(resolve, 20));
    });
    await waitFor(() =>
      expect(
        screen.getByText('Run a query below to visualize the graph.'),
      ).toBeTruthy(),
    );
  });

  it('shows a spinner while permissions are loading', () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: () => false,
      loading: true,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    expect(screen.getByRole('progressbar')).toBeInTheDocument();
    expect(
      screen.queryByText('You do not have access to the query console.'),
    ).not.toBeInTheDocument();
  });

  it('shows no-access message when loaded without query permission', () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: () => false,
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    expect(
      screen.getByText('You do not have access to the query console.'),
    ).toBeInTheDocument();
  });

  it('renders the console when query permission is present', () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    expect(screen.getByTestId('schema-panel')).toBeInTheDocument();
    expect(
      screen.getByRole('textbox', { name: 'Cypher query' }),
    ).toBeInTheDocument();
  });

  it('restores the schema panel open state from localStorage', () => {
    window.localStorage.setItem(
      'seizu:query-console:schema-panel-open',
      'false',
    );
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    expect(screen.getByTestId('schema-panel')).toHaveAttribute(
      'data-open',
      'false',
    );
  });

  it('persists the schema panel toggle state to localStorage', async () => {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permission === 'query:execute',
      loading: false,
      currentUser: null,
    });

    render(<QueryConsole />, { wrapper: Wrapper });

    expect(
      window.localStorage.getItem('seizu:query-console:schema-panel-open'),
    ).toBe('true');

    fireEvent.click(screen.getByRole('button', { name: 'Toggle schema' }));

    await waitFor(() => {
      expect(
        window.localStorage.getItem('seizu:query-console:schema-panel-open'),
      ).toBe('false');
    });
  });
});

describe('QueryConsole query generation', () => {
  let fetchSpy: jest.SpyInstance;
  let profilesSpy: jest.SpyInstance;
  let generateResponder: (body: Record<string, unknown>) => Promise<Response>;
  let consoleModels: QueryConsoleModelOptions;

  function json(body: unknown, status = 200) {
    return Promise.resolve(
      new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
      }),
    );
  }

  function generated(overrides: Record<string, unknown> = {}) {
    return {
      query: 'MATCH (a:AWSAccount) RETURN a LIMIT 25',
      explanation: 'Every AWS account.',
      errors: [],
      warnings: [],
      history_id: 'h-gen',
      model_id: 'openai/fast',
      reasoning_effort: 'low',
      profile_name: 'Fast',
      ...overrides,
    };
  }

  function generateCalls() {
    return fetchSpy.mock.calls.filter(
      ([url]) => url === '/api/v1/query/generate',
    );
  }

  function renderConsole({
    feature = true,
    permissions = ['query:execute', 'chat:use'],
  }: { feature?: boolean; permissions?: string[] } = {}) {
    mockUsePermissionState.mockReturnValue({
      hasPermission: (permission: string) => permissions.includes(permission),
      loading: false,
      currentUser: null,
    });
    return render(
      <AuthConfigContext
        value={{ auth_required: false, oidc: null, loaded: true }}
      >
        <FeaturesContext
          value={{
            chat: true,
            chat_schedules: false,
            chat_connections: false,
            query_generation: feature,
          }}
        >
          <QueryConsole />
        </FeaturesContext>
      </AuthConfigContext>,
      { wrapper: Wrapper },
    );
  }

  function ask(question: string) {
    const input = screen.getByRole('textbox', { name: 'Question' });
    fireEvent.change(input, { target: { value: question } });
    fireEvent.keyDown(input, { key: 'Enter' });
  }

  function questionValue() {
    return (
      screen.getByRole('textbox', { name: 'Question' }) as HTMLTextAreaElement
    ).value;
  }

  function editorValue() {
    return (
      screen.getByRole('textbox', {
        name: 'Cypher query',
      }) as HTMLTextAreaElement
    ).value;
  }

  beforeEach(() => {
    jest.clearAllMocks();
    window.localStorage.clear();
    graphRenders.length = 0;
    latestGraphProps = null;
    consoleModels = { available: true, profiles: [], default_profile_id: null };
    generateResponder = () => json(generated());
    // Stubbed rather than fetched: another suite replaces this module for the
    // whole process, so the real hook is not reliably the one that runs.
    profilesSpy = jest
      .spyOn(generateQueryApi, 'useQueryConsoleModels')
      .mockImplementation(() => ({ options: consoleModels, loading: false }));
    fetchSpy = jest.spyOn(global, 'fetch').mockImplementation((input, init) => {
      const url = String(input);
      if (url === '/api/v1/query/generate') {
        return generateResponder(JSON.parse(String(init?.body)));
      }
      return json({}, 404);
    });
  });

  afterEach(() => {
    fetchSpy.mockRestore();
    profilesSpy.mockRestore();
    cleanup();
  });

  it('offers no Ask field when the feature is off', () => {
    renderConsole({ feature: false });
    expect(screen.queryByRole('textbox', { name: 'Question' })).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Cypher query' })).toBeTruthy();
  });

  it('offers no Ask field without chat:use', () => {
    renderConsole({ permissions: ['query:execute'] });
    expect(screen.queryByRole('textbox', { name: 'Question' })).toBeNull();
  });

  it('runs a validated query by its history entry and keeps the question above it', async () => {
    renderConsole();

    ask('list my aws accounts');

    await waitFor(() => expect(latestGraphProps?.queryHistoryId).toBe('h-gen'));
    expect(latestGraphProps?.cypher).toBeUndefined();
    expect(JSON.parse(generateCalls()[0][1].body)).toEqual({
      question: 'list my aws accounts',
      current_query: '',
      thread_id: panelProps().activeThreadId,
    });
    expect(editorValue()).toBe('MATCH (a:AWSAccount) RETURN a LIMIT 25');
    const question = screen.getByTestId('query-origin');
    expect(question.textContent).toContain('list my aws accounts');
    expect(question.textContent).toContain('Every AWS account.');
    expect(question.textContent).toContain('Fast · low');
    // The field is ready for the next question.
    expect(questionValue()).toBe('');
  });

  it('records a refinement and a hand edit under the question they came from', async () => {
    renderConsole();
    ask('list my aws accounts');
    await screen.findByTestId('query-origin');
    ask('only production');
    await waitFor(() => expect(generateCalls()).toHaveLength(2));
    const threads = generateCalls().map(
      ([, init]) => JSON.parse(init.body).thread_id,
    );
    expect(threads[0]).toBeTruthy();
    expect(threads[1]).toBe(threads[0]);

    await waitFor(() => expect(screen.queryByText(/Generating/)).toBeNull());
    const editor = screen.getByRole('textbox', { name: 'Cypher query' });
    fireEvent.change(editor, { target: { value: 'RETURN 5' } });
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
    expect(latestGraphProps?.cypher).toBe('RETURN 5');
    expect(latestGraphProps?.queryThreadId).toBe(threads[0]);
  });

  it('changes the query in the editor with the next question', async () => {
    renderConsole();
    ask('list my aws accounts');
    await screen.findByTestId('query-origin');

    // Whatever the editor holds is what changes, a hand edit included.
    fireEvent.change(screen.getByRole('textbox', { name: 'Cypher query' }), {
      target: { value: 'MATCH (a:AWSAccount) RETURN a.name' },
    });
    ask('only production');
    await waitFor(() => expect(generateCalls()).toHaveLength(2));
    expect(JSON.parse(generateCalls()[1][1].body)).toMatchObject({
      question: 'only production',
      current_query: 'MATCH (a:AWSAccount) RETURN a.name',
    });
    await waitFor(() =>
      expect(screen.getByTestId('query-origin').textContent).toContain(
        'only production',
      ),
    );
  });

  it('sends the question whenever there is one, and otherwise runs the query', async () => {
    renderConsole();
    const question = screen.getByRole('textbox', { name: 'Question' });
    const editor = screen.getByRole('textbox', { name: 'Cypher query' });
    expect(screen.getByRole('button', { name: 'Run query' })).toBeDisabled();

    fireEvent.change(editor, { target: { value: 'RETURN 1' } });
    // Enter in the empty field does not run what is below it.
    fireEvent.keyDown(question, { key: 'Enter' });
    expect(latestGraphProps).toBeNull();

    fireEvent.change(question, { target: { value: 'something else' } });
    expect(editor).toHaveAttribute('readonly');
    expect(screen.queryByRole('button', { name: 'Run query' })).toBeNull();
    // Even the editor's own shortcut asks.
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });
    await waitFor(() => expect(generateCalls()).toHaveLength(1));
    expect(latestGraphProps?.cypher).toBeUndefined();

    // Answered: the field is empty, so the query is editable and can be run.
    await screen.findByTestId('query-origin');
    expect(editor).not.toHaveAttribute('readonly');
    expect(screen.getByRole('button', { name: 'Run query' })).toBeEnabled();
  });

  it.each([
    [
      'the clear button',
      () =>
        fireEvent.click(screen.getByRole('button', { name: 'Clear question' })),
    ],
    [
      'Escape',
      () =>
        fireEvent.keyDown(screen.getByRole('textbox', { name: 'Question' }), {
          key: 'Escape',
        }),
    ],
  ])('unlocks the query when %s empties the question', (_name, clear) => {
    renderConsole();
    const editor = screen.getByRole('textbox', { name: 'Cypher query' });
    fireEvent.change(editor, { target: { value: 'RETURN 1' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'Question' }), {
      target: { value: 'never mind' },
    });

    clear();

    expect(questionValue()).toBe('');
    fireEvent.click(screen.getByRole('button', { name: 'Run query' }));
    expect(latestGraphProps?.cypher).toBe('RETURN 1');
    expect(generateCalls()).toHaveLength(0);
  });

  it('drops an unsent question when a run is opened', () => {
    renderConsole();
    fireEvent.change(screen.getByRole('textbox', { name: 'Question' }), {
      target: { value: 'half a thought' },
    });

    act(() =>
      panelProps().onHistorySelect({
        history_id: 'h-old',
        user_id: 'u1',
        query: 'RETURN 2',
        executed_at: '2026-01-01T00:00:00Z',
        thread_id: 't-old',
      }),
    );

    expect(questionValue()).toBe('');
    expect(editorValue()).toBe('RETURN 2');
    expect(
      screen.getByRole('textbox', { name: 'Cypher query' }),
    ).not.toHaveAttribute('readonly');
  });

  it('drops the question once a hand-edited query runs', async () => {
    renderConsole();
    ask('everything');
    await screen.findByTestId('query-origin');

    const editor = screen.getByRole('textbox', { name: 'Cypher query' });
    fireEvent.change(editor, {
      target: { value: 'MATCH (n) RETURN n LIMIT 5' },
    });
    fireEvent.keyDown(editor, { key: 'Enter', ctrlKey: true });

    expect(latestGraphProps?.cypher).toBe('MATCH (n) RETURN n LIMIT 5');
    expect(screen.queryByTestId('query-origin')).toBeNull();
  });

  it('puts an invalid query in the editor without running it', async () => {
    generateResponder = () =>
      json(
        generated({
          query: 'MATCH (n RETURN n',
          errors: ['Invalid input'],
          history_id: null,
        }),
      );
    renderConsole();

    ask('broken please');

    await waitFor(() =>
      expect(screen.getByTestId('query-origin').textContent).toContain(
        'Invalid input',
      ),
    );
    expect(screen.getByTestId('query-origin').textContent).toContain(
      'did not validate',
    );
    expect(latestGraphProps).toBeNull();
    expect(editorValue()).toBe('MATCH (n RETURN n');
  });

  it('keeps the question when generation fails', async () => {
    generateResponder = () => json({ error: 'Query generation failed' }, 502);
    renderConsole();

    ask('anything');

    await waitFor(() =>
      expect(screen.getByTestId('ask-failure').textContent).toContain(
        'could not be generated',
      ),
    );
    expect(
      (screen.getByRole('textbox', { name: 'Question' }) as HTMLTextAreaElement)
        .value,
    ).toBe('anything');
    expect(latestGraphProps).toBeNull();
  });

  it('shows why a chosen model profile cannot be used', async () => {
    generateResponder = () =>
      json({ error: 'The selected model profile is no longer available' }, 503);
    renderConsole();

    ask('anything');

    await waitFor(() =>
      expect(screen.getByTestId('ask-failure').textContent).toContain(
        'no longer available',
      ),
    );
  });

  it('keeps where the query came from when changing it fails', async () => {
    renderConsole();
    ask('list my aws accounts');
    await screen.findByTestId('query-origin');
    generateResponder = () => json({ error: 'Query generation failed' }, 502);
    ask('only production');

    await screen.findByTestId('ask-failure');
    expect(questionValue()).toBe('only production');
    expect(editorValue()).toBe('MATCH (a:AWSAccount) RETURN a LIMIT 25');
    expect(screen.getByTestId('query-origin').textContent).toContain(
      'list my aws accounts',
    );
  });

  it('cancels a generation and ignores its late answer', async () => {
    let finish: (response: Response) => void = () => undefined;
    let aborted = false;
    generateResponder = () =>
      new Promise<Response>((resolve) => {
        finish = resolve;
      });
    fetchSpy.mockImplementation((_input, init) => {
      init?.signal?.addEventListener('abort', () => {
        aborted = true;
      });
      return generateResponder({});
    });
    renderConsole();

    ask('slow question');
    expect(await screen.findByText(/Generating · \d+s/)).toBeTruthy();
    expect(screen.getByTestId('query-composer').getAttribute('aria-busy')).toBe(
      'true',
    );

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(aborted).toBe(true);
    await act(async () => {
      finish(
        new Response(JSON.stringify(generated()), {
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });

    expect(latestGraphProps).toBeNull();
    expect(screen.queryByText(/Generating/)).toBeNull();
    expect(
      (screen.getByRole('textbox', { name: 'Question' }) as HTMLTextAreaElement)
        .value,
    ).toBe('slow question');
  });

  it('drops a generation in flight when the page is left', async () => {
    let finish: (response: Response) => void = () => undefined;
    let aborted = false;
    fetchSpy.mockImplementation((_input, init) => {
      init?.signal?.addEventListener('abort', () => {
        aborted = true;
      });
      return new Promise<Response>((resolve) => {
        finish = resolve;
      });
    });
    const { rerender } = renderConsole();

    ask('slow question');
    expect(await screen.findByText(/Generating · \d+s/)).toBeTruthy();

    // Another page replaces the console; the router (and its probe) stays.
    rerender(<div />);
    expect(aborted).toBe(true);
    await act(async () => {
      finish(
        new Response(JSON.stringify(generated()), {
          headers: { 'Content-Type': 'application/json' },
        }),
      );
    });

    expect(currentSearch).toBe('');
  });

  function fastProfile(
    efforts: QueryConsoleModelOptions['profiles'][number]['reasoning_efforts'],
  ) {
    return {
      profile_id: 'p-fast',
      name: 'Fast',
      description: '',
      model_id: 'openai/fast',
      default_reasoning_effort: efforts[0],
      reasoning_efforts: efforts,
    };
  }

  it('sends the picked model profile and reasoning level', async () => {
    consoleModels = {
      available: true,
      profiles: [fastProfile(['low', 'high'])],
      default_profile_id: 'p-fast',
    };
    renderConsole();
    await screen.findByText('Fast · low');

    const input = screen.getByRole('textbox', { name: 'Question' });
    fireEvent.change(input, { target: { value: 'anything' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    await waitFor(() => expect(generateCalls()).toHaveLength(1));
    expect(JSON.parse(generateCalls()[0][1].body)).toMatchObject({
      model_profile_id: 'p-fast',
      reasoning_effort: 'low',
    });
  });

  it('hides the picker when there is only one model and level', async () => {
    consoleModels = {
      available: true,
      profiles: [fastProfile(['low'])],
      default_profile_id: 'p-fast',
    };
    renderConsole();

    expect(
      screen.queryByRole('combobox', { name: 'Model and reasoning' }),
    ).toBeNull();
    const input = screen.getByRole('textbox', { name: 'Question' });
    fireEvent.change(input, { target: { value: 'anything' } });
    fireEvent.keyDown(input, { key: 'Enter' });

    // The one choice is still sent, so the server runs what the console offers.
    await waitFor(() => expect(generateCalls()).toHaveLength(1));
    expect(JSON.parse(generateCalls()[0][1].body)).toMatchObject({
      model_profile_id: 'p-fast',
      reasoning_effort: 'low',
    });
  });

  it('offers no Ask field when no profile enables the console', () => {
    consoleModels = {
      available: false,
      profiles: [],
      default_profile_id: null,
    };
    renderConsole();

    expect(screen.queryByRole('textbox', { name: 'Question' })).toBeNull();
    expect(screen.getByRole('textbox', { name: 'Cypher query' })).toBeTruthy();
  });

  it('starts a new query from scratch after a generated one ran', async () => {
    renderConsole();
    ask('list my aws accounts');
    await waitFor(() => expect(latestGraphProps?.queryHistoryId).toBe('h-gen'));
    await waitFor(() => expect(currentSearch).toBe('?h=h-gen'));

    act(() => panelProps().onNewQuery());

    await waitFor(() => expect(currentSearch).toBe(''));
    expect(editorValue()).toBe('');
    expect(screen.queryByTestId('query-origin')).toBeNull();
    expect(
      screen.getByText('Run a query below to visualize the graph.'),
    ).toBeTruthy();
    expect(questionValue()).toBe('');

    // Back returns to the query that was cleared.
    latestGraphProps = null;
    act(() => {
      void probeNavigate!(-1);
    });
    await waitFor(() => expect(latestGraphProps?.queryHistoryId).toBe('h-gen'));
  });

  it('returns the cursor to the field in use when starting over', () => {
    renderConsole();
    for (const name of ['Question', 'Cypher query']) {
      const field = screen.getByRole('textbox', { name });
      act(() => field.focus());
      fireEvent.change(field, { target: { value: 'half a thought' } });
      act(() => panelProps().onNewQuery());
      expect((field as HTMLTextAreaElement).value).toBe('');
      expect(document.activeElement).toBe(field);
    }
  });
});
