import { render, screen, waitFor, cleanup } from '@testing-library/react';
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

  it('redirects to the IDP authorize URL when refresh fails', async () => {
    const assignMock = withMockLocation('http://test/reports/abc?x=1');
    refreshSpy.mockRejectedValue(
      new authClient.AuthRequestError(401, 'Session expired'),
    );
    beginLoginSpy.mockResolvedValue({
      authorize_url: 'http://idp/authorize?state=xyz',
    });

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    await waitFor(() => {
      expect(beginLoginSpy).toHaveBeenCalledWith('/reports/abc?x=1');
    });
    await waitFor(() => {
      expect(assignMock).toHaveBeenCalledWith('http://idp/authorize?state=xyz');
    });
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

  it('retries when the login endpoint answers 503', async () => {
    const randomSpy = jest.spyOn(Math, 'random').mockReturnValue(0.5);
    const assignMock = withMockLocation('http://test/reports/abc');
    refreshSpy.mockRejectedValue(
      new authClient.AuthRequestError(401, 'No session'),
    );
    beginLoginSpy
      .mockRejectedValueOnce(
        new authClient.AuthRequestError(503, 'OIDC provider unavailable'),
      )
      .mockResolvedValue({ authorize_url: 'http://idp/authorize?state=1' });

    render(
      <AuthConfigContext.Provider value={AUTH_CONFIG_REQUIRED}>
        <AuthProvider>
          <ChildThatReadsAuth />
        </AuthProvider>
      </AuthConfigContext.Provider>,
    );

    await waitFor(
      () => {
        expect(assignMock).toHaveBeenCalledWith('http://idp/authorize?state=1');
      },
      { timeout: 10_000 },
    );
    expect(beginLoginSpy).toHaveBeenCalledTimes(2);

    randomSpy.mockRestore();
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
