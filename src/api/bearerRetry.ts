/** What to do about an API request whose access token the server refused. */
export interface RejectedTokenHandler {
  /** A token to replay the request with, or null when there is none. */
  renew: (rejectedToken: string) => Promise<string | null>;
  /** The replay was refused as well. */
  onReplayRejected: () => void;
}

function sentBearer(
  input: RequestInfo | URL,
  init: RequestInit | undefined,
): string | null {
  if (typeof input !== 'string' || !input.startsWith('/api/')) return null;
  const value = new Headers(init?.headers).get('Authorization');
  return value?.startsWith('Bearer ') ? value.slice('Bearer '.length) : null;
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
    const token = await handler.renew(rejected);
    if (token === null) return res;

    const headers = new Headers(init?.headers);
    headers.set('Authorization', `Bearer ${token}`);
    const replay = await original.call(window, input, { ...init, headers });
    if (replay.status === 401) handler.onReplayRejected();
    return replay;
  };

  const installed = Object.assign(wrapped, original) as typeof window.fetch;
  window.fetch = installed;
  return () => {
    if (window.fetch === installed) window.fetch = original;
  };
}
