import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { useContext, type ReactElement } from 'react';
import * as authClient from 'src/api/authClient';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import AuthProvider, {
  _resetInflightRefreshForTests,
  unavailableRetryDelayMs,
} from 'src/components/AuthProvider';

const AUTH_CONFIG_REQUIRED = {
  auth_required: true,
  oidc: null,
  loaded: true,
};

const AUTH_CONFIG_DISABLED = {
  auth_required: false,
  oidc: null,
  loaded: true,
};

const AUTH_CONFIG_LOADING = {
  auth_required: true,
  oidc: null,
  loaded: false,
};

function ChildThatReadsAuth(): ReactElement {
  const { accessToken, isLoading } = useContext(AuthContext);
  return (
    <div>
      <span data-testid="token">{accessToken ?? 'NO_TOKEN'}</span>
      <span data-testid="loading">{isLoading ? 'LOADING' : 'READY'}</span>
    </div>
  );
}

const originalLocation = window.location;
let refreshSpy: jest.SpyInstance;
let beginLoginSpy: jest.SpyInstance;

function withMockLocation(href: string): jest.Mock {
  const url = new URL(href);
  const assignMock = jest.fn();
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: {
      ...originalLocation,
      assign: assignMock,
      href,
      origin: url.origin,
      pathname: url.pathname,
      search: url.search,
      hash: url.hash,
    },
  });
  return assignMock;
}

describe('AuthProvider', () => {
  beforeEach(() => {
    jest.useFakeTimers();
    _resetInflightRefreshForTests();
    refreshSpy = jest.spyOn(authClient, 'refreshSession');
    beginLoginSpy = jest.spyOn(authClient, 'beginLogin');
  });

  afterEach(() => {
    cleanup();
    jest.useRealTimers();
    refreshSpy.mockRestore();
    beginLoginSpy.mockRestore();
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: originalLocation,
    });
  });

  it('shows nothing while loading and renders children once refresh succeeds', async () => {
    refreshSpy.mockResolvedValue({
      access_token: 'AT-1',
      expires_in: 300,
      token_type: 'Bearer',
    });

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    expect(screen.queryByTestId('token')).toBeNull();
    await waitFor(() => {
      expect(screen.getByTestId('token').textContent).toBe('AT-1');
    });
    expect(screen.getByTestId('loading').textContent).toBe('READY');
    expect(refreshSpy).toHaveBeenCalledTimes(1);
  });

  it('renders children immediately when auth is disabled', async () => {
    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_DISABLED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );
    await waitFor(() => {
      expect(screen.getByTestId('loading').textContent).toBe('READY');
    });
    expect(screen.getByTestId('token').textContent).toBe('NO_TOKEN');
    expect(refreshSpy).not.toHaveBeenCalled();
  });

  it('does not touch the auth endpoints until config has loaded', async () => {
    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_LOADING}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    // Children stay hidden (still loading) and no BFF call has fired — acting
    // on the optimistic auth_required:true default would hit /auth/refresh and
    // /auth/login on a server that may have auth disabled.
    expect(screen.queryByTestId('token')).toBeNull();
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(beginLoginSpy).not.toHaveBeenCalled();
  });

  it('offers a login on the first load rather than leaving for it', async () => {
    const assignMock = withMockLocation('http://test/reports/abc?x=1');
    refreshSpy.mockRejectedValue(
      new authClient.AuthRequestError(401, 'Session expired'),
    );
    beginLoginSpy
      .mockRejectedValueOnce(
        new authClient.AuthRequestError(503, 'OIDC provider unavailable'),
      )
      .mockResolvedValue({ authorize_url: 'http://idp/authorize?state=xyz' });

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    const button = await screen.findByRole('button', { name: 'Sign in' });
    expect(screen.queryByTestId('token')).toBeNull();
    expect(beginLoginSpy).not.toHaveBeenCalled();

    fireEvent.click(button);
    await screen.findByText(/Sign-in is unavailable/);
    expect(assignMock).not.toHaveBeenCalled();

    fireEvent.click(button);
    await waitFor(() => {
      expect(assignMock).toHaveBeenCalledWith('http://idp/authorize?state=xyz');
    });
    expect(beginLoginSpy).toHaveBeenLastCalledWith('/reports/abc?x=1');
  });

  it('leaves the sign-in page when another tab has signed in', async () => {
    refreshSpy.mockRejectedValueOnce(
      new authClient.AuthRequestError(401, 'No session'),
    );
    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );
    await screen.findByRole('button', { name: 'Sign in' });

    refreshSpy.mockResolvedValueOnce({
      access_token: 'AT-1',
      expires_in: 300,
      token_type: 'Bearer',
    });
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => {
      expect(screen.getByTestId('token').textContent).toBe('AT-1');
    });
    expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();
  });

  it('retries a 503 refresh instead of starting a login', async () => {
    // The server keeps the cookie on 503 (identity provider or key service
    // unreachable), so the next attempt can succeed with no login at all.
    const randomSpy = jest.spyOn(Math, 'random').mockReturnValue(0.5);
    const setTimeoutSpy = jest.spyOn(globalThis, 'setTimeout');
    refreshSpy
      .mockRejectedValueOnce(
        new authClient.AuthRequestError(
          503,
          'Encryption service unavailable',
          3,
        ),
      )
      .mockResolvedValue({
        access_token: 'AT-AFTER-OUTAGE',
        expires_in: 300,
        token_type: 'Bearer',
      });

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    await waitFor(
      () => {
        expect(screen.getByTestId('token').textContent).toBe('AT-AFTER-OUTAGE');
      },
      { timeout: 10_000 },
    );
    expect(refreshSpy).toHaveBeenCalledTimes(2);
    expect(beginLoginSpy).not.toHaveBeenCalled();
    // Retry-After (3s) outweighs the first backoff step (2s).
    const scheduledDelays = setTimeoutSpy.mock.calls.map((call) => call[1]);
    expect(scheduledDelays).toContain(3_000);

    setTimeoutSpy.mockRestore();
    randomSpy.mockRestore();
  });

  it('retries a first load that cannot reach the server', async () => {
    refreshSpy
      .mockRejectedValueOnce(new TypeError('Failed to fetch'))
      .mockResolvedValue({
        access_token: 'AT-1',
        expires_in: 300,
        token_type: 'Bearer',
      });
    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );
    await waitFor(
      () => {
        expect(screen.getByTestId('token').textContent).toBe('AT-1');
      },
      { timeout: 10_000 },
    );
    expect(beginLoginSpy).not.toHaveBeenCalled();
  });

  it('does not auto-start login on the logged-out page', async () => {
    withMockLocation('http://test/logged-out');
    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('loading').textContent).toBe('READY');
    });
    expect(screen.getByTestId('token').textContent).toBe('NO_TOKEN');
    expect(refreshSpy).not.toHaveBeenCalled();
    expect(beginLoginSpy).not.toHaveBeenCalled();
  });

  it('serializes refresh through the Web Locks API when available', async () => {
    const requestMock = jest.fn((_name: string, cb: () => Promise<unknown>) =>
      cb(),
    );
    Object.defineProperty(navigator, 'locks', {
      configurable: true,
      value: { request: requestMock },
    });
    refreshSpy.mockResolvedValue({
      access_token: 'AT-LOCK',
      expires_in: 300,
      token_type: 'Bearer',
    });

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('token').textContent).toBe('AT-LOCK');
    });
    expect(requestMock).toHaveBeenCalledWith(
      'seizu-auth-refresh',
      expect.any(Function),
    );

    // Restore the absent-by-default state so other tests exercise the fallback.
    Object.defineProperty(navigator, 'locks', {
      configurable: true,
      value: undefined,
    });
  });

  it('schedules a follow-up refresh ~30s before token expiry', async () => {
    // Don't try to *drive* the follow-up refresh — that requires manually
    // advancing fake timers, which deadlocks @testing-library's waitFor
    // (its polling can't progress) and starves React's scheduler. Instead,
    // let the mount refresh resolve via waitFor (which auto-advances fake
    // timers), then assert the follow-up timer was *scheduled* with the
    // right delay by inspecting the setTimeout spy.
    refreshSpy.mockResolvedValue({
      access_token: 'AT-1',
      expires_in: 300,
      token_type: 'Bearer',
    });
    const setTimeoutSpy = jest.spyOn(globalThis, 'setTimeout');

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('token').textContent).toBe('AT-1');
    });

    // ttl(300s) - lead(30s) = 270s → 270_000ms.
    const scheduledDelays = setTimeoutSpy.mock.calls.map((call) => call[1]);
    expect(scheduledDelays).toContain(270_000);

    setTimeoutSpy.mockRestore();
  });

  describe('once a session is held', () => {
    const originalFetch = window.fetch;
    const token = (value: string, account: string | null = 'alice') => ({
      access_token: value,
      expires_in: 300,
      token_type: 'Bearer',
      account,
    });
    const callApi = (bearer: string) =>
      window.fetch('/api/v1/reports', {
        headers: { Authorization: `Bearer ${bearer}` },
      });
    // Answers 401 to every token but the accepted one.
    const serverAccepting = (accepted: string | null) =>
      jest.fn(async (_input: unknown, init?: RequestInit) => {
        const sent = new Headers(init?.headers).get('Authorization');
        return new Response('{}', {
          status: sent === `Bearer ${accepted}` ? 200 : 401,
        });
      });
    const banner = () => screen.queryByText(/Your session has expired/);

    async function renderSignedIn(
      fetchMock = serverAccepting('AT-1'),
      account: string | null = 'alice',
    ) {
      window.fetch = fetchMock as unknown as typeof window.fetch;
      refreshSpy.mockResolvedValueOnce(token('AT-1', account));
      const view = render(
        <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
          <AuthProvider>
            <ChildThatReadsAuth />
          </AuthProvider>
        </AuthConfigContext.Provider>,
      );
      await waitFor(() => {
        expect(screen.getByTestId('token').textContent).toBe('AT-1');
      });
      return { ...view, fetchMock };
    }

    // `act(async)` never settles under the fake timers the other tests use.
    beforeEach(() => {
      jest.useRealTimers();
    });

    afterEach(() => {
      cleanup();
      window.fetch = originalFetch;
    });

    it('replays a rejected request with a renewed token', async () => {
      const { fetchMock } = await renderSignedIn(serverAccepting('AT-2'));
      refreshSpy.mockResolvedValueOnce(token('AT-2'));

      let res: Response | undefined;
      await act(async () => {
        res = await callApi('AT-1');
      });

      expect(res?.status).toBe(200);
      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(screen.getByTestId('token').textContent).toBe('AT-2');
      expect(banner()).toBeNull();
    });

    it('shows the banner over the page when the session is gone', async () => {
      const assignMock = withMockLocation('http://test/app/reports/abc?x=1');
      await renderSignedIn(serverAccepting(null));
      refreshSpy.mockRejectedValue(
        new authClient.AuthRequestError(401, 'Session expired'),
      );

      await act(async () => {
        expect((await callApi('AT-1')).status).toBe(401);
      });

      expect(banner()).not.toBeNull();
      expect(screen.getByTestId('token')).toBeTruthy();
      // Leaving the page is the user's decision.
      expect(beginLoginSpy).not.toHaveBeenCalled();

      beginLoginSpy.mockResolvedValue({ authorize_url: 'http://idp/a' });
      fireEvent.click(screen.getByRole('button', { name: 'Sign in again' }));
      await waitFor(() => {
        expect(assignMock).toHaveBeenCalledWith('http://idp/a');
      });
      expect(beginLoginSpy).toHaveBeenCalledWith('/app/reports/abc?x=1');
      // Usable again, as leaving the page can be cancelled.
      await waitFor(() => {
        expect(
          screen
            .getByRole('button', { name: 'Sign in again' })
            .hasAttribute('disabled'),
        ).toBe(false);
      });
    });

    it('says so when sign-in cannot start', async () => {
      await renderSignedIn(serverAccepting(null));
      refreshSpy.mockRejectedValue(
        new authClient.AuthRequestError(401, 'Session expired'),
      );
      await act(async () => {
        await callApi('AT-1');
      });

      beginLoginSpy.mockRejectedValue(new TypeError('Failed to fetch'));
      fireEvent.click(screen.getByRole('button', { name: 'Sign in again' }));
      await waitFor(() => {
        expect(screen.getByText(/Sign-in is unavailable/)).toBeTruthy();
      });
    });

    it('shows the banner when a renewed token is rejected too', async () => {
      const { fetchMock } = await renderSignedIn(serverAccepting(null));
      refreshSpy.mockResolvedValueOnce(token('AT-2'));

      await act(async () => {
        expect((await callApi('AT-1')).status).toBe(401);
      });

      expect(fetchMock).toHaveBeenCalledTimes(2);
      expect(banner()).not.toBeNull();
    });

    it('clears the banner when another tab has signed in', async () => {
      await renderSignedIn(serverAccepting(null));
      refreshSpy.mockRejectedValueOnce(
        new authClient.AuthRequestError(401, 'Session expired'),
      );
      await act(async () => {
        await callApi('AT-1');
      });
      expect(banner()).not.toBeNull();

      refreshSpy.mockResolvedValueOnce(token('AT-3'));
      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });

      expect(screen.getByTestId('token').textContent).toBe('AT-3');
      expect(banner()).toBeNull();
    });

    it('refreshes on wake only when overdue, and keeps retrying a network failure', async () => {
      await renderSignedIn();
      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });
      expect(refreshSpy).toHaveBeenCalledTimes(1);

      // Asleep past the token's expiry, and awake before the network is.
      const later = Date.now() + 600_000;
      const nowSpy = jest.spyOn(Date, 'now').mockReturnValue(later);
      refreshSpy.mockRejectedValueOnce(new TypeError('Failed to fetch'));
      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });
      expect(banner()).not.toBeNull();
      expect(beginLoginSpy).not.toHaveBeenCalled();

      refreshSpy.mockResolvedValueOnce(token('AT-2'));
      await act(async () => {
        window.dispatchEvent(new Event('online'));
      });
      nowSpy.mockRestore();
      expect(screen.getByTestId('token').textContent).toBe('AT-2');
      expect(banner()).toBeNull();
    });

    it('never replays or carries on as a different account', async () => {
      const { fetchMock } = await renderSignedIn(serverAccepting('AT-BOB'));
      refreshSpy.mockResolvedValue(token('AT-BOB', 'bob'));

      await act(async () => {
        expect((await callApi('AT-1')).status).toBe(401);
      });

      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('token').textContent).toBe('AT-1');
      expect(screen.getByText(/A different account signed in/)).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Reload' })).toBeTruthy();

      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });
      expect(screen.getByTestId('token').textContent).toBe('AT-1');

      // The first account signing back in is what recovers the page.
      refreshSpy.mockResolvedValue(token('AT-2'));
      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });
      expect(screen.getByTestId('token').textContent).toBe('AT-2');
      expect(screen.queryByText(/A different account signed in/)).toBeNull();
    });

    it('renews without replaying when the account is unknown', async () => {
      const { fetchMock } = await renderSignedIn(serverAccepting('AT-2'), null);
      refreshSpy.mockResolvedValueOnce(token('AT-2', null));
      await act(async () => {
        expect((await callApi('AT-1')).status).toBe(401);
      });
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(screen.getByTestId('token').textContent).toBe('AT-2');
      expect(banner()).toBeNull();
    });

    const wakeOverdue = async (aheadMs = 600_000) => {
      const nowSpy = jest
        .spyOn(Date, 'now')
        .mockReturnValue(Date.now() + aheadMs);
      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });
      nowSpy.mockRestore();
    };

    it('does not replay a request made before the account was known', async () => {
      let refuse = () => {};
      const fetchMock = jest.fn(
        (_input: unknown, _init?: RequestInit) =>
          new Promise<Response>((resolve) => {
            refuse = () => resolve(new Response('{}', { status: 401 }));
          }),
      );
      await renderSignedIn(fetchMock, null);
      const pending = callApi('AT-1');
      refreshSpy.mockResolvedValueOnce(token('AT-BOB', 'bob'));
      await wakeOverdue();
      expect(screen.getByTestId('token').textContent).toBe('AT-BOB');

      await act(async () => {
        refuse();
        expect((await pending).status).toBe(401);
      });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('remembers its account across a refresh that does not name one', async () => {
      await renderSignedIn();
      refreshSpy.mockResolvedValueOnce(token('AT-2', null));
      await wakeOverdue();
      expect(screen.getByTestId('token').textContent).toBe('AT-2');

      refreshSpy.mockResolvedValueOnce(token('AT-BOB', 'bob'));
      await wakeOverdue(1_200_000);
      expect(screen.getByTestId('token').textContent).toBe('AT-2');
      expect(screen.getByText(/A different account signed in/)).toBeTruthy();
    });

    it('ignores a late refusal of a token it no longer holds', async () => {
      let refuse = () => {};
      const fetchMock = jest.fn((_input: unknown, init?: RequestInit) => {
        const refused = new Response('{}', { status: 401 });
        const sent = new Headers(init?.headers).get('Authorization');
        if (sent === 'Bearer AT-1') return Promise.resolve(refused);
        return new Promise<Response>((resolve) => {
          refuse = () => resolve(refused);
        });
      });
      await renderSignedIn(fetchMock);
      refreshSpy.mockResolvedValueOnce(token('AT-2'));
      const pending = callApi('AT-1');
      await waitFor(() => {
        expect(fetchMock).toHaveBeenCalledTimes(2);
      });

      const nowSpy = jest
        .spyOn(Date, 'now')
        .mockReturnValue(Date.now() + 600_000);
      refreshSpy.mockResolvedValueOnce(token('AT-3'));
      await act(async () => {
        window.dispatchEvent(new Event('focus'));
      });
      nowSpy.mockRestore();
      expect(screen.getByTestId('token').textContent).toBe('AT-3');

      await act(async () => {
        refuse();
        expect((await pending).status).toBe(401);
      });
      expect(banner()).toBeNull();
    });

    it('lets a caller abort while the renewal is pending', async () => {
      const { fetchMock } = await renderSignedIn(serverAccepting('AT-2'));
      let finish = () => {};
      refreshSpy.mockReturnValueOnce(
        new Promise((resolve) => {
          finish = () => resolve(token('AT-2'));
        }),
      );
      const controller = new AbortController();
      const outcome = window
        .fetch('/api/v1/reports', {
          headers: { Authorization: 'Bearer AT-1' },
          signal: controller.signal,
        })
        .then(
          () => 'settled',
          (error: Error) => error.name,
        );
      await waitFor(() => {
        expect(refreshSpy).toHaveBeenCalledTimes(2);
      });
      controller.abort();
      expect(await outcome).toBe('AbortError');
      expect(fetchMock).toHaveBeenCalledTimes(1);

      // The renewal itself still completes for everyone else.
      await act(async () => {
        finish();
      });
      expect(screen.getByTestId('token').textContent).toBe('AT-2');
    });

    it('leaves requests without a bearer token alone', async () => {
      const { fetchMock } = await renderSignedIn(serverAccepting(null));
      expect((await window.fetch('/api/v1/auth/x')).status).toBe(401);
      expect(fetchMock).toHaveBeenCalledTimes(1);
      expect(refreshSpy).toHaveBeenCalledTimes(1);
    });

    it('removes its fetch wrapper on unmount', async () => {
      const { unmount, fetchMock } = await renderSignedIn();
      expect(window.fetch).not.toBe(fetchMock);
      unmount();
      expect(window.fetch).toBe(fetchMock as unknown as typeof window.fetch);
    });
  });
});

describe('unavailableRetryDelayMs', () => {
  let randomSpy: jest.SpyInstance;

  beforeEach(() => {
    randomSpy = jest.spyOn(Math, 'random').mockReturnValue(0.5);
  });

  afterEach(() => {
    randomSpy.mockRestore();
  });

  it('backs off exponentially up to a minute', () => {
    expect(unavailableRetryDelayMs(1, null)).toBe(2_000);
    expect(unavailableRetryDelayMs(2, null)).toBe(4_000);
    expect(unavailableRetryDelayMs(5, null)).toBe(32_000);
    expect(unavailableRetryDelayMs(6, null)).toBe(60_000);
    expect(unavailableRetryDelayMs(30, null)).toBe(60_000);
  });

  it('never retries sooner than Retry-After, however long it is', () => {
    expect(unavailableRetryDelayMs(1, 5)).toBe(5_000);
    expect(unavailableRetryDelayMs(4, 5)).toBe(16_000);
    expect(unavailableRetryDelayMs(1, 3_600)).toBe(3_600_000);
  });

  it('jitters the client backoff, never the server hint', () => {
    randomSpy.mockReturnValue(0);
    // 2s backoff jitters down to 1.6s; Retry-After 5s still holds.
    expect(unavailableRetryDelayMs(1, 5)).toBe(5_000);
    // 16s backoff jitters down to 12.8s, still above the 5s hint.
    expect(unavailableRetryDelayMs(4, 5)).toBe(12_800);
  });

  it('jitters by up to 20% either way', () => {
    randomSpy.mockReturnValue(0);
    expect(unavailableRetryDelayMs(1, null)).toBe(1_600);
    randomSpy.mockReturnValue(0.999_999);
    expect(unavailableRetryDelayMs(1, null)).toBe(2_400);
  });
});
