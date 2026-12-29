import {
  render,
  screen,
  fireEvent,
  cleanup,
  waitFor,
  within,
} from '@testing-library/react';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import QueryConsoleHistoryPanel from 'src/components/QueryConsoleHistoryPanel';
import * as historyApi from 'src/hooks/useQueryHistory';

const theme = createTheme();

function Wrapper({ children }: { children: React.ReactNode }) {
  return <ThemeProvider theme={theme}>{children}</ThemeProvider>;
}

const ENTRIES: historyApi.QueryHistoryItem[] = [
  {
    history_id: 'h2',
    user_id: 'u1',
    query: 'MATCH (n) RETURN n LIMIT 5',
    executed_at: '2024-01-02T08:30:00Z',
    thread_id: 't1',
  },
  {
    history_id: 'h1',
    user_id: 'u1',
    query: 'MATCH (n) RETURN n',
    executed_at: '2024-01-01T12:00:00Z',
    prompt: 'show me every node',
    thread_id: 't1',
  },
];

const THREADS: historyApi.QueryHistoryThread[] = [
  {
    thread_id: 't1',
    user_id: 'u1',
    title: 'Every node',
    created_at: '2024-01-01T12:00:00Z',
    updated_at: '2024-01-02T08:30:00Z',
    entry_count: 2,
    latest: ENTRIES[0],
  },
  {
    thread_id: 't2',
    user_id: 'u1',
    title: 'RETURN 1',
    created_at: '2024-01-01T10:00:00Z',
    updated_at: '2024-01-01T10:00:00Z',
    entry_count: 1,
    latest: {
      history_id: 'h0',
      user_id: 'u1',
      query: 'RETURN 1',
      executed_at: '2024-01-01T10:00:00Z',
      thread_id: 't2',
    },
  },
];

type ThreadsState = ReturnType<typeof historyApi.useQueryThreads>;

const fetchThreads = jest.fn();
const fetchHistory = jest.fn();
const rename = jest.fn();

function threadPage(total = THREADS.length) {
  return { items: THREADS, total, page: 1, per_page: 20 };
}

function mockThreads(overrides: Partial<ThreadsState> = {}) {
  jest.spyOn(historyApi, 'useQueryThreads').mockReturnValue({
    loading: false,
    error: null,
    data: threadPage(),
    authReady: true,
    fetchThreads,
    ...overrides,
  });
}

function renderPanel(
  props: Partial<React.ComponentProps<typeof QueryConsoleHistoryPanel>> = {},
) {
  return render(
    <QueryConsoleHistoryPanel
      onQuerySelect={jest.fn()}
      onShowRuns={jest.fn()}
      {...props}
    />,
    { wrapper: Wrapper },
  );
}

describe('QueryConsoleHistoryPanel', () => {
  beforeEach(() => {
    fetchThreads.mockReset();
    fetchHistory.mockReset();
    rename.mockReset();
    mockThreads();
    jest
      .spyOn(historyApi, 'useQueryHistory')
      .mockImplementation((threadId: string) => ({
        loading: false,
        error: null,
        data: {
          items: ENTRIES.filter((item) => item.thread_id === threadId),
          total: 2,
          page: 1,
          per_page: 20,
        },
        authReady: true,
        fetchHistory,
      }));
    jest.spyOn(historyApi, 'useRenameQueryThread').mockReturnValue(rename);
  });

  afterEach(() => {
    cleanup();
    jest.restoreAllMocks();
  });

  it('shows a spinner on the first load only', () => {
    mockThreads({ loading: true, data: null });
    const { unmount } = renderPanel();
    expect(screen.getByRole('progressbar')).toBeInTheDocument();
    unmount();

    mockThreads({ loading: true });
    renderPanel();
    expect(screen.queryByRole('progressbar')).toBeNull();
    expect(screen.getByText('Every node')).toBeInTheDocument();
  });

  it('shows an error message on failure', () => {
    mockThreads({ error: new Error('fetch failed'), data: null });
    renderPanel();
    expect(screen.getByText('Failed to load history')).toBeInTheDocument();
  });

  it('shows an empty state', () => {
    mockThreads({ data: { items: [], total: 0, page: 1, per_page: 20 } });
    renderPanel();
    expect(screen.getByText(/No history yet/)).toBeInTheDocument();
  });

  it('lists each query once, closed, with how many runs it has when several', () => {
    renderPanel();
    expect(screen.getByText('Every node')).toBeInTheDocument();
    expect(screen.getByText(/^2 runs/)).toBeInTheDocument();
    // A single run has nothing to open.
    expect(screen.getByText('RETURN 1')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Show runs of RETURN 1' }),
    ).toBeNull();
    expect(screen.queryByText('show me every node')).toBeNull();
  });

  it('opens the latest run of a query', () => {
    const onQuerySelect = jest.fn();
    renderPanel({ onQuerySelect });
    fireEvent.click(screen.getByText('Every node'));
    expect(onQuerySelect).toHaveBeenCalledWith(ENTRIES[0]);
  });

  it('shows the runs of a query and opens the one picked', () => {
    const onQuerySelect = jest.fn();
    renderPanel({ onQuerySelect });
    fireEvent.click(
      screen.getByRole('button', { name: 'Show runs of Every node' }),
    );

    const runs = within(
      screen.getByRole('list', { name: 'Runs of Every node' }),
    );
    expect(fetchHistory).toHaveBeenCalledWith(1, 6);
    // The first run in full, then only what the next one changed.
    expect(runs.getByText('MATCH (n) RETURN n')).toBeInTheDocument();
    expect(runs.getByText('LIMIT 5').tagName).toBe('INS');
    expect(runs.queryByText('MATCH (n) RETURN n LIMIT 5')).toBeNull();
    // Only the generated run is marked.
    expect(
      runs.getAllByRole('img', { name: 'Generated from a question' }),
    ).toHaveLength(1);
    expect(onQuerySelect).not.toHaveBeenCalled();
    fireEvent.click(runs.getByText('show me every node'));
    expect(onQuerySelect).toHaveBeenCalledWith(ENTRIES[1]);
  });

  it('opens the query the console is on, until it is closed or another is active', async () => {
    const { rerender } = renderPanel({ activeThreadId: 't1' });
    expect(
      screen.getByRole('list', { name: 'Runs of Every node' }),
    ).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('button', { name: 'Hide runs of Every node' }),
    );
    expect(
      screen.getByRole('button', { name: 'Show runs of Every node' }),
    ).toHaveAttribute('aria-expanded', 'false');

    rerender(
      <QueryConsoleHistoryPanel
        onQuerySelect={jest.fn()}
        onShowRuns={jest.fn()}
        activeThreadId="t2"
      />,
    );
    // Its one run is the row itself, so that is what is marked.
    expect(
      screen.getByRole('button', { name: /^RETURN 1/, current: true }),
    ).toHaveClass('Mui-selected');
  });

  it('shows the latest five runs and links to the rest', () => {
    const many = Array.from({ length: 6 }, (_, i) => ({
      ...ENTRIES[0],
      history_id: `h${9 - i}`,
      query: `RETURN ${9 - i}`,
    }));
    jest.spyOn(historyApi, 'useQueryHistory').mockReturnValue({
      loading: false,
      error: null,
      data: { items: many, total: 9, page: 1, per_page: 6 },
      authReady: true,
      fetchHistory,
    });
    const onShowRuns = jest.fn();
    renderPanel({ activeThreadId: 't1', activeHistoryId: 'h2', onShowRuns });

    expect(fetchHistory).toHaveBeenCalledWith(1, 6);
    const list = within(
      screen.getByRole('list', { name: 'Runs of Every node' }),
    );
    expect(list.getAllByRole('button')).toHaveLength(6);
    // The fifth is compared with a sixth that is not shown.
    expect(list.getAllByRole('button')[4].querySelector('ins')).not.toBeNull();

    const all = list.getByRole('button', { name: /All 9 runs/ });
    expect(all).toHaveTextContent('An older run is open');
    fireEvent.click(all);
    expect(onShowRuns).toHaveBeenCalledWith(THREADS[0]);
  });

  it('shows a run in full, with its changes marked, on hover', async () => {
    renderPanel({ activeThreadId: 't1' });
    fireEvent.mouseOver(screen.getByText('LIMIT 5'));
    const tooltip = await screen.findByRole('tooltip');
    expect(tooltip).toHaveTextContent('MATCH (n) RETURN n LIMIT 5');
    expect(within(tooltip).getByText('LIMIT 5').tagName).toBe('INS');
  });

  it('marks the run on screen rather than its query', () => {
    renderPanel({ activeThreadId: 't1', activeHistoryId: 'h1' });
    const runs = within(
      screen.getByRole('list', { name: 'Runs of Every node' }),
    );
    expect(runs.getAllByRole('button', { current: true })).toHaveLength(1);
    expect(
      runs.getByRole('button', { name: /show me every node/ }),
    ).toHaveClass('Mui-selected');
    expect(screen.getByRole('button', { name: /^Every node/ })).not.toHaveClass(
      'Mui-selected',
    );
  });

  async function openRename() {
    fireEvent.click(
      screen.getByRole('button', { name: 'Actions for Every node' }),
    );
    fireEvent.click(await screen.findByRole('menuitem', { name: 'Rename' }));
    const input = await screen.findByLabelText('Query name');
    fireEvent.change(input, { target: { value: '  All of it ' } });
    fireEvent.keyDown(input, { key: 'Enter' });
  }

  it('renames a query and reloads the list', async () => {
    rename.mockResolvedValue(undefined);
    renderPanel();
    fetchThreads.mockClear();
    await openRename();

    await waitFor(() => expect(fetchThreads).toHaveBeenCalledWith(1, 20));
    expect(rename).toHaveBeenCalledWith('t1', 'All of it');
    await waitFor(() =>
      expect(screen.queryByLabelText('Query name')).toBeNull(),
    );
  });

  it('keeps the dialog open when a rename fails', async () => {
    rename.mockRejectedValue(new Error('HTTP 500'));
    renderPanel();
    await openRename();

    expect(
      await screen.findByText(/Failed to rename query/),
    ).toBeInTheDocument();
    expect(screen.getByLabelText('Query name')).toBeInTheDocument();
  });

  it('paginates only when there is more than one page', () => {
    const { container, unmount } = renderPanel();
    expect(container.querySelector('nav')).toBeNull();
    unmount();

    mockThreads({ data: threadPage(50) });
    renderPanel();
    fireEvent.click(screen.getByRole('button', { name: 'Go to page 2' }));
    expect(fetchThreads).toHaveBeenLastCalledWith(2, 20);
  });

  it('reloads the first page when a query completes', () => {
    mockThreads({ data: threadPage(50) });
    const { rerender } = renderPanel({ refreshTrigger: 0 });
    expect(fetchThreads).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Go to page 2' }));

    rerender(
      <QueryConsoleHistoryPanel
        onQuerySelect={jest.fn()}
        onShowRuns={jest.fn()}
        refreshTrigger={1}
      />,
    );
    expect(fetchThreads).toHaveBeenLastCalledWith(1, 20);
  });
});
