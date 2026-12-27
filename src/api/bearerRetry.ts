/** What to do about an API request whose access token the server refused. */
export interface RejectedTokenHandler {
  /** A token to replay the request with, or null when there is none. */
  renew: (rejectedToken: string) => Promise<string | null>;
  /** The replay was refused as well; `token` is the one it carried. */
  onReplayRejected: (token: string) => void;
}

function sentBearer(
  input: RequestInfo | URL,
  init: RequestInit | undefined,
): string | null {
  if (typeof input !== 'string' || !input.startsWith('/api/')) return null;
  const value = new Headers(init?.headers).get('Authorization');
  return value?.startsWith('Bearer ') ? value.slice('Bearer '.length) : null;
}

/** Settle with `promise`, or reject as soon as `signal` aborts. The work behind
 *  `promise` is shared and carries on for its other callers. */
function untilAborted<T>(
  promise: Promise<T>,
  signal: AbortSignal | null | undefined,
): Promise<T> {
  if (!signal) return promise;
  return new Promise<T>((resolve, reject) => {
    const onAbort = () => reject(signal.reason as Error);
    if (signal.aborted) {
      onAbort();
      return;
    }
    signal.addEventListener('abort', onAbort, { once: true });
    promise
      .then(resolve, reject)
      .finally(() => signal.removeEventListener('abort', onAbort));
  });
}

/**
 * Wrap `window.fetch` so an API request answered 401 is replayed once with a
 * renewed token (AUTH-005). Requests without a bearer token, which include
 * the cookie-authenticated /api/v1/auth/* calls, pass straight through.
 * Returns the function that removes the wrapper.
 */
export function installBearerRetry(handler: RejectedTokenHandler): () => void {
  const original = window.fetch;

  const wrapped = async (
    input: RequestInfo | URL,
    init?: RequestInit,
  ): Promise<Response> => {
    const res = await original.call(window, input, init);
    if (res.status !== 401) return res;
    const rejected = sentBearer(input, init);
    if (rejected === null) return res;
    const token = await untilAborted(handler.renew(rejected), init?.signal);
    if (token === null) return res;

    const headers = new Headers(init?.headers);
    headers.set('Authorization', `Bearer ${token}`);
    const replay = await original.call(window, input, { ...init, headers });
    if (replay.status === 401) handler.onReplayRejected(token);
    return replay;
  };

  const installed = Object.assign(wrapped, original) as typeof window.fetch;
  window.fetch = installed;
  return () => {
    if (window.fetch === installed) window.fetch = original;
  };
}
