# AUTH-005 — An expired session is announced over the page, not navigated away from

**Applies to:** `src/components/AuthProvider.tsx`, `src/api/bearerRetry.ts`,
`src/components/SessionExpiredBanner.tsx`

Once the app holds a session, losing it shows a banner whose button starts the
login. Only the first load, with nothing on screen yet, redirects by itself.
An API request answered 401 is replayed once with a renewed token, and the
banner appears when that is not possible. Any refresh failure other than a 401
is retried, because the session cookie may still be good.

**Why not redirect automatically:** the refresh runs on a timer, so the
redirect would land while someone is editing a report or writing a message, and
take the unsaved work with it.

**Why a wrapper around `window.fetch`:** the API is called with plain `fetch`
from around thirty modules, each reading its own errors. A shared helper would
have to be adopted by all of them, and a new caller that missed it would
silently go back to showing a raw error. The wrapper lives only as long as
`AuthProvider` does, and touches only `/api/` requests carrying a bearer token.
Replaying is safe for writes too: a 401 is raised while resolving the caller,
before the route runs.

**Why the wake events:** timers do not run while a machine sleeps. The refresh
came due during sleep and ran before the network was back; the login attempted
after it failed as well, and nothing was scheduled to try again, so every later
request failed with the expired token.
