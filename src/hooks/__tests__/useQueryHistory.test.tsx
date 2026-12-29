import { renderHook, act, waitFor } from '@testing-library/react';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import {
  useQueryHistory,
  useFetchHistoryItem,
  useQueryThreads,
  useRenameQueryThread,
} from 'src/hooks/useQueryHistory';

const AUTH_CONFIG_NO_OIDC = {
  auth_required: false,
  oidc: null,
  loaded: true,
};

function makeWrapper(authRequired: boolean, accessToken: string | null) {
  return function Wrapper({ children }: { children: React.ReactNode }) {
    return (
      <AuthConfigContext.Provider
        value={{ ...AUTH_CONFIG_NO_OIDC, auth_required: authRequired }}
      >
        <AuthContext.Provider value={{ accessToken, isLoading: false }}>
          {children}
        </AuthContext.Provider>
      </AuthConfigContext.Provider>
    );
  };
}

const HISTORY_PAGE = {
  items: [
    {
      history_id: '1',
      user_id: 'u1',
      query: 'MATCH (n) RETURN n',
      executed_at: '2024-01-01T00:00:00Z',
    },
  ],
  total: 1,
  page: 1,
  per_page: 20,
};

describe('useQueryHistory', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('does not fetch when auth_required and accessToken is null', () => {
    global.fetch = jest.fn();
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(true, null),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it('fetches with correct URL parameters', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_PAGE),
    });
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchHistory(2, 10);
    });
    expect(global.fetch).toHaveBeenCalledWith(
      '/api/v1/query-history?page=2&per_page=10&thread_id=t1',
      expect.any(Object),
    );
  });

  it('returns data on success', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_PAGE),
    });
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.data).toEqual(HISTORY_PAGE);
    expect(result.current.error).toBeNull();
  });

  it('sets error state on non-ok response', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: false,
      status: 500,
      json: () => Promise.resolve({}),
    });
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBeInstanceOf(Error);
    expect(result.current.data).toBeNull();
  });

  it('sets error state on network failure', async () => {
    global.fetch = jest.fn().mockRejectedValue(new Error('Network error'));
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    await waitFor(() => expect(result.current.loading).toBe(false));
    expect(result.current.error).toBeInstanceOf(Error);
    expect(result.current.data).toBeNull();
  });

  it('includes Authorization header when accessToken is set', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_PAGE),
    });
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(true, 'mytoken'),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    expect(global.fetch).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: 'Bearer mytoken' }),
      }),
    );
  });

  it('does not include Authorization header when no token', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_PAGE),
    });
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    const headers = (global.fetch as jest.Mock).mock.calls[0][1].headers;
    expect(headers).not.toHaveProperty('Authorization');
  });

  it('sets loading: true while fetching', () => {
    let resolveFetch!: (v: unknown) => void;
    global.fetch = jest.fn().mockReturnValue(
      new Promise((res) => {
        resolveFetch = res;
      }),
    );
    const { result } = renderHook(() => useQueryHistory('t1'), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchHistory(1, 20);
    });
    expect(result.current.loading).toBe(true);
    // Clean up
    act(() => {
      resolveFetch({ ok: true, json: () => Promise.resolve(HISTORY_PAGE) });
    });
  });
});

describe('useQueryThreads', () => {
  it('fetches the requested page and keeps it while the next one loads', async () => {
    const page = { items: [], total: 0, page: 1, per_page: 20 };
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(page),
    });
    const { result } = renderHook(() => useQueryThreads(), {
      wrapper: makeWrapper(false, null),
    });
    act(() => result.current.fetchThreads(1, 20));
    await waitFor(() => expect(result.current.data).toEqual(page));
    expect(global.fetch).toHaveBeenCalledWith(
      '/api/v1/query-threads?page=1&per_page=20',
      expect.any(Object),
    );

    global.fetch = jest.fn().mockReturnValue(new Promise(() => undefined));
    act(() => result.current.fetchThreads(2, 20));
    expect(result.current.loading).toBe(true);
    expect(result.current.data).toEqual(page);
  });

  it('ignores an earlier request that answers last', async () => {
    const answers: Array<(value: unknown) => void> = [];
    global.fetch = jest.fn().mockImplementation(
      () =>
        new Promise((resolve) => {
          answers.push(resolve);
        }),
    );
    const { result } = renderHook(() => useQueryThreads(), {
      wrapper: makeWrapper(false, null),
    });
    act(() => {
      result.current.fetchThreads(1, 20);
      result.current.fetchThreads(2, 20);
    });
    const answer = (page: number) => ({
      ok: true,
      json: () => Promise.resolve({ items: [], total: 0, page, per_page: 20 }),
    });
    await act(async () => {
      answers[1](answer(2));
    });
    await act(async () => {
      answers[0](answer(1));
    });
    expect(result.current.data?.page).toBe(2);
  });
});

describe('useRenameQueryThread', () => {
  it('patches the title and rejects when refused', async () => {
    global.fetch = jest.fn().mockResolvedValue({ ok: true });
    const { result } = renderHook(() => useRenameQueryThread(), {
      wrapper: makeWrapper(false, null),
    });
    await result.current('t1', 'Mine');
    expect(global.fetch).toHaveBeenCalledWith(
      '/api/v1/query-threads/t1',
      expect.objectContaining({
        method: 'PATCH',
        body: JSON.stringify({ title: 'Mine' }),
      }),
    );

    global.fetch = jest.fn().mockResolvedValue({ ok: false, status: 404 });
    await expect(result.current('t1', 'Mine')).rejects.toThrow('HTTP 404');
  });
});

// ---------------------------------------------------------------------------
// useFetchHistoryItem
// ---------------------------------------------------------------------------

const HISTORY_ITEM = {
  history_id: '42',
  user_id: 'u1',
  query: 'MATCH (n) RETURN n',
  executed_at: '2024-06-01T10:00:00Z',
};

describe('useFetchHistoryItem', () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it('returns null when auth_required and accessToken is null', async () => {
    global.fetch = jest.fn();
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(true, null),
    });
    const item = await result.current('42');
    expect(item).toBeNull();
    expect(global.fetch).not.toHaveBeenCalled();
  });

  it('fetches from /api/v1/query-history/{id}', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_ITEM),
    });
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(false, null),
    });
    await result.current('42');
    expect(global.fetch).toHaveBeenCalledWith(
      '/api/v1/query-history/42',
      expect.any(Object),
    );
  });

  it('returns the history item on success', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_ITEM),
    });
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(false, null),
    });
    const item = await result.current('42');
    expect(item).toEqual(HISTORY_ITEM);
  });

  it('returns null on non-ok response', async () => {
    global.fetch = jest.fn().mockResolvedValue({ ok: false, status: 404 });
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(false, null),
    });
    const item = await result.current('missing');
    expect(item).toBeNull();
  });

  it('returns null on network failure', async () => {
    global.fetch = jest.fn().mockRejectedValue(new Error('Network error'));
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(false, null),
    });
    const item = await result.current('42');
    expect(item).toBeNull();
  });

  it('includes Authorization header when accessToken is set', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_ITEM),
    });
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(true, 'tok-xyz'),
    });
    await result.current('42');
    expect(global.fetch).toHaveBeenCalledWith(
      expect.any(String),
      expect.objectContaining({
        headers: expect.objectContaining({ Authorization: 'Bearer tok-xyz' }),
      }),
    );
  });

  it('does not include Authorization header when no token', async () => {
    global.fetch = jest.fn().mockResolvedValue({
      ok: true,
      json: () => Promise.resolve(HISTORY_ITEM),
    });
    const { result } = renderHook(() => useFetchHistoryItem(), {
      wrapper: makeWrapper(false, null),
    });
    await result.current('42');
    const headers = (global.fetch as jest.Mock).mock.calls[0][1].headers;
    expect(headers).not.toHaveProperty('Authorization');
  });
});
