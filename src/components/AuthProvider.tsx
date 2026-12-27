import { ReactNode, useState, useEffect, useContext } from 'react';
import {
  AuthRequestError,
  beginLogin,
  refreshSession,
  type RefreshResponse,
} from 'src/api/authClient';
import { installBearerRetry } from 'src/api/bearerRetry';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import SessionExpiredBanner, {
  type SessionProblem,
} from 'src/components/SessionExpiredBanner';
import { currentPath } from 'src/utils/currentPath';

// Module-level dedup of in-flight refreshes. React StrictMode double-mounts
// effects in dev, which would fire two /auth/refresh calls in parallel — and
// since Authentik rotates refresh tokens, the second call would race the
// first and get 401 from a now-rotated cookie. Sharing one in-flight promise
// across concurrent callers eliminates the race *within one tab*.
let inflightRefresh: Promise<RefreshResponse> | null = null;

// Cross-tab serialization. The per-document promise above can't see other
// tabs, so two tabs whose proactive-refresh timers fire together would POST
// the *same* refresh token concurrently. With refresh-token rotation the IDP
// rotates on the first request and rejects the second as a replay — and
// reuse-detecting IDPs may revoke the entire token family, logging every tab
// out. The Web Locks API lets only one tab hold this named lock at a time, so
// the second tab waits until the first has rolled the session cookie and then
// refreshes against the new token. Where Web Locks is unavailable (older
// browsers, insecure contexts, the test env) we degrade to per-tab dedup.
const REFRESH_LOCK_NAME = 'seizu-auth-refresh';

function withCrossTabLock<T>(fn: () => Promise<T>): Promise<T> {
  const lockManager: LockManager | undefined =
    typeof navigator === 'undefined' ? undefined : navigator.locks;
  if (!lockManager) {
    return fn();
  }
  return lockManager.request(REFRESH_LOCK_NAME, fn) as Promise<T>;
}

function refreshOnce(): Promise<RefreshResponse> {
  if (!inflightRefresh) {
    inflightRefresh = withCrossTabLock(() => refreshSession()).finally(() => {
      inflightRefresh = null;
    });
  }
  return inflightRefresh;
}

// Reset hook for tests — concurrent module state would otherwise leak
// between test cases.
export function _resetInflightRefreshForTests(): void {
  inflightRefresh = null;
}

const REFRESH_LEAD_TIME_SECONDS = 30;
const REFRESH_LEAD_TIME_FLOOR_MS = 5_000;
const DEFAULT_ACCESS_TOKEN_TTL_SECONDS = 300;
const LOGGED_OUT_PATH = '/logged-out';
const UNAVAILABLE_RETRY_BASE_MS = 2_000;
const UNAVAILABLE_RETRY_MAX_MS = 60_000;

function isUnavailable(error: unknown): error is AuthRequestError {
  return error instanceof AuthRequestError && error.status === 503;
}

// Delay before retrying after the nth consecutive failure: the client's own
// backoff, exponential from 2s to 60s with +/-20% jitter so clients that
// failed together do not all retry together, and never sooner than the
// server's Retry-After, however long that is.
export function unavailableRetryDelayMs(
  attempt: number,
  retryAfterSeconds: number | null,
): number {
  const backoff = Math.min(
    UNAVAILABLE_RETRY_MAX_MS,
    UNAVAILABLE_RETRY_BASE_MS * 2 ** Math.max(0, attempt - 1),
  );
  const jittered = Math.round(backoff * (0.8 + Math.random() * 0.4));
  return Math.max(jittered, (retryAfterSeconds ?? 0) * 1000);
}

interface AuthProviderProps {
  children: ReactNode;
}

function AuthProvider({ children }: AuthProviderProps) {
  const { auth_required, loaded } = useContext(AuthConfigContext);
  const [session, setSession] = useState<{ accessToken: string } | null>(null);
  // Why the held token can no longer be renewed, when it cannot.
  const [problem, setProblem] = useState<SessionProblem | null>(null);

  // The logged-out page is a terminal state, not a session to bootstrap.
  const loggedOut = window.location.pathname === LOGGED_OUT_PATH;
  // Hold until the real config arrives. The auth_required:true default is
  // optimistic; bootstrapping a login flow against it would fire
  // /auth/refresh (401) and /auth/login (503) on a server with auth
  // disabled, before GET /api/v1/config reports auth_required:false.
  const needsSession = auth_required && loaded && !loggedOut;
  // Derived rather than a flag three branches of the effect have to lower:
  // "auth is required and we do not yet have the session it needs".
  const isLoading = auth_required && (!loaded || (needsSession && !session));

  useEffect(() => {
    if (!needsSession) return undefined;

    let cancelled = false;
    let refreshTimer: ReturnType<typeof setTimeout> | null = null;
    let failedAttempts = 0;
    let running: Promise<string | null> | null = null;
    // The session as this effect sees it; the state above is for rendering.
    let held: {
      token: string;
      account: string | null;
      expiresAt: number;
      refreshAt: number;
    } | null = null;
    let hasProblem = false;
    // The server's Retry-After: no attempt of any kind before this time.
    let notBefore = 0;

    function report(value: SessionProblem | null): void {
      if (cancelled) return;
      hasProblem = value !== null;
      setProblem(value);
    }

    function schedule(delay: number): void {
      if (refreshTimer !== null) clearTimeout(refreshTimer);
      refreshTimer = setTimeout(() => {
        void renew();
      }, delay);
    }

    // The session cookie may still be good (the server or a service it needs
    // could not be reached), so keep trying, and keep any access token already
    // held meanwhile.
    function retryLater(error: unknown): void {
      const retryAfterSeconds =
        error instanceof AuthRequestError ? error.retryAfterSeconds : null;
      failedAttempts += 1;
      notBefore = Date.now() + (retryAfterSeconds ?? 0) * 1000;
      schedule(unavailableRetryDelayMs(failedAttempts, retryAfterSeconds));
    }

    async function startLogin(): Promise<void> {
      try {
        const { authorize_url } = await beginLogin(currentPath());
        window.location.assign(authorize_url);
      } catch (loginError) {
        if (cancelled) return;
        // Any other answer (OIDC not configured) leaves the user on the
        // loading state; asking again would get the same one.
        if (
          isUnavailable(loginError) ||
          !(loginError instanceof AuthRequestError)
        ) {
          retryLater(loginError);
        }
      }
    }

    async function refresh(): Promise<string | null> {
      try {
        const {
          access_token,
          expires_in,
          account = null,
        } = await refreshOnce();
        if (cancelled) return null;
        failedAttempts = 0;
        notBefore = 0;
        if (held?.account && account && held.account !== account) {
          // Another tab signed in as someone else. This page and any draft in
          // it belong to the first account, so it never takes the new token
          // (AUTH-005).
          report('account-changed');
          return null;
        }
        const ttl = expires_in ?? DEFAULT_ACCESS_TOKEN_TTL_SECONDS;
        const delay = Math.max(
          REFRESH_LEAD_TIME_FLOOR_MS,
          (ttl - REFRESH_LEAD_TIME_SECONDS) * 1000,
        );
        const now = Date.now();
        held = {
          token: access_token,
          account,
          expiresAt: now + ttl * 1000,
          refreshAt: now + delay,
        };
        setSession({ accessToken: access_token });
        report(null);
        schedule(delay);
        return access_token;
      } catch (error) {
        if (cancelled) return null;
        if (held === null) {
          // Nothing is on screen yet, so there is nothing to lose by leaving.
          if (isUnavailable(error)) retryLater(error);
          else await startLogin();
        } else if (error instanceof AuthRequestError && error.status === 401) {
          // The session is over. Leaving is the user's call: the page may
          // hold unsaved work (AUTH-005).
          report('expired');
        } else {
          if (Date.now() >= held.expiresAt) report('expired');
          retryLater(error);
        }
        return null;
      }
    }

    function renew(): Promise<string | null> {
      running ??= refresh().finally(() => {
        running = null;
      });
      return running;
    }

    // Timers do not run while a machine sleeps, and are throttled in a hidden
    // tab, so an overdue refresh is made when the page comes back. A session
    // with a problem is tried again too: another tab may have signed in.
    function onWake(): void {
      if (document.visibilityState === 'hidden' || held === null) return;
      const now = Date.now();
      if ((hasProblem || now >= held.refreshAt) && now >= notBefore) {
        void renew();
      }
    }

    const removeBearerRetry = installBearerRetry({
      renew: async (rejectedToken) => {
        if (cancelled || held === null || hasProblem) return null;
        const { account } = held;
        // Unless it was renewed since the request was sent.
        if (rejectedToken === held.token) {
          const token = Date.now() >= notBefore ? await renew() : null;
          if (token === null) {
            // renew() reports what it can tell; an outage is not one of those.
            if (!hasProblem) report('expired');
            return null;
          }
        }
        // A request is only ever repeated as the account that made it, so not
        // when the server cannot name the account.
        return account !== null && account === held.account ? held.token : null;
      },
      onReplayRejected: (token) => {
        if (token === held?.token) report('expired');
      },
    });
    document.addEventListener('visibilitychange', onWake);
    window.addEventListener('focus', onWake);
    window.addEventListener('online', onWake);

    void renew();

    return () => {
      cancelled = true;
      if (refreshTimer !== null) clearTimeout(refreshTimer);
      removeBearerRetry();
      document.removeEventListener('visibilitychange', onWake);
      window.removeEventListener('focus', onWake);
      window.removeEventListener('online', onWake);
    };
  }, [needsSession]);

  const accessToken = loggedOut ? null : (session?.accessToken ?? null);

  return (
    <AuthContext.Provider value={{ accessToken, isLoading }}>
      {isLoading ? null : children}
      {needsSession && problem && <SessionExpiredBanner problem={problem} />}
    </AuthContext.Provider>
  );
}

export default AuthProvider;
