import {
  render,
  screen,
  fireEvent,
  cleanup,
  waitFor,
  within,
} from '@testing-library/react';
import QueryRunHistory from 'src/components/QueryRunHistory';
import * as authHeadersApi from 'src/hooks/useAuthHeaders';
import type { QueryHistoryItem } from 'src/hooks/useQueryHistory';

const PAGE = 50;

/** Newest first: run N is `RETURN N`, a minute after the one before it. */
function runs(count: number): QueryHistoryItem[] {
  return Array.from({ length: count }, (_, i) => {
    const n = count - i;
    return {
      history_id: `h${String(n).padStart(3, '0')}`,
      user_id: 'u1',
      query: `RETURN ${n}`,
      executed_at: new Date(Date.UTC(2024, 0, 1, 12, n)).toISOString(),
      prompt: n === 1 ? 'the first question' : null,
      thread_id: 't1',
    };
  });
}

const authHeaders = () => ({ Authorization: 'Bearer t' });
const checkAuthReady = () => true;
const realFetch = globalThis.fetch;
const fetchMock = jest.fn();

/** Answers as the server does; `all` may gain runs between requests. */
function serve(all: QueryHistoryItem[]) {
  fetchMock.mockImplementation((url: string) => {
    const before = new URL(url, 'http://x').searchParams.get('before');
    const from = before
      ? all.findIndex((item) => item.history_id === before) + 1
      : 0;
    const items = all.slice(from, from + PAGE);
    return Promise.resolve({
      ok: true,
      json: () =>
        Promise.resolve({
          items,
          total: all.length - from,
          page: 1,
          per_page: PAGE,
        }),
    });
  });
}

const rows = () =>
  within(screen.getByRole('list', { name: 'Runs of this query' })).getAllByRole(
    'button',
  );

describe('QueryRunHistory', () => {
  beforeEach(() => {
    fetchMock.mockReset();
    globalThis.fetch = fetchMock as unknown as typeof fetch;
    jest.spyOn(authHeadersApi, 'useAuthHeaders').mockReturnValue({
      authReady: true,
      checkAuthReady,
      authHeaders,
    } as unknown as ReturnType<typeof authHeadersApi.useAuthHeaders>);
  });

  afterEach(() => {
    cleanup();
    globalThis.fetch = realFetch;
    jest.restoreAllMocks();
  });

  it('lists every run with what it changed, and opens the one picked', async () => {
    const all = runs(3);
    serve(all);
    const onSelect = jest.fn();
    render(
      <QueryRunHistory
        threadId="t1"
        activeHistoryId="h002"
        onSelect={onSelect}
      />,
    );
    await waitFor(() => expect(rows()).toHaveLength(3));
    expect(rows()[0].querySelector('del')).toHaveTextContent('2');
    expect(rows()[0].querySelector('ins')).toHaveTextContent('3');
    expect(rows()[1]).toHaveAttribute('aria-current', 'true');
    expect(screen.queryByRole('button', { name: /older runs/ })).toBeNull();

    fireEvent.click(screen.getByText('the first question'));
    expect(onSelect).toHaveBeenCalledWith(all[2]);
  });

  it('adds older runs on request, holding back one it cannot compare', async () => {
    serve(runs(60));
    render(<QueryRunHistory threadId="t1" onSelect={jest.fn()} />);
    await waitFor(() => expect(rows()).toHaveLength(49));
    expect(rows()[48].querySelector('ins')).not.toBeNull();

    fireEvent.click(screen.getByRole('button', { name: /older runs \(11\)/ }));
    await waitFor(() => expect(rows()).toHaveLength(60));
    expect(screen.queryByRole('button', { name: /older runs/ })).toBeNull();
  });

  it('repeats nothing when a run is added between pages', async () => {
    const all = runs(60);
    serve(all);
    render(<QueryRunHistory threadId="t1" onSelect={jest.fn()} />);
    await waitFor(() => expect(rows()).toHaveLength(49));

    all.unshift({ ...all[0], history_id: 'h061', query: 'RETURN 61' });
    fireEvent.click(screen.getByRole('button', { name: /older runs/ }));
    await waitFor(() => expect(rows()).toHaveLength(60));
    expect(screen.queryByText('Run again, unchanged')).toBeNull();
    expect(screen.queryByRole('button', { name: /older runs/ })).toBeNull();
  });

  it('shows the run on screen when it is the last of a page', async () => {
    serve(runs(130));
    render(
      <QueryRunHistory
        threadId="t1"
        activeHistoryId="h081"
        onSelect={jest.fn()}
      />,
    );
    await waitFor(() => expect(rows()).toHaveLength(99));
    expect(rows()[49]).toHaveAttribute('aria-current', 'true');
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('loads as far back as the run on screen', async () => {
    serve(runs(130));
    render(
      <QueryRunHistory
        threadId="t1"
        activeHistoryId="h005"
        onSelect={jest.fn()}
      />,
    );
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(rows()).toHaveLength(130));
    expect(
      rows().filter((row) => row.getAttribute('aria-current') === 'true'),
    ).toHaveLength(1);
  });

  it('reports a failure once and retries on request', async () => {
    fetchMock.mockResolvedValue({ ok: false, status: 500 });
    render(<QueryRunHistory threadId="t1" onSelect={jest.fn()} />);
    expect(
      await screen.findByText('Failed to load history'),
    ).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);

    serve(runs(2));
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(rows()).toHaveLength(2));
  });

  it('says so when nothing has been recorded', async () => {
    serve([]);
    render(<QueryRunHistory threadId="t1" onSelect={jest.fn()} />);
    expect(await screen.findByText(/No runs recorded yet/)).toBeInTheDocument();
  });
});
