# AUTH-005 — An expired session is announced over the page, not navigated away from

**Applies to:** `src/components/AuthProvider.tsx`, `src/api/bearerRetry.ts`,
`src/components/SessionExpiredBanner.tsx`, `reporting/routes/auth.py`

The app never leaves for the identity provider by itself. Losing a session
shows a banner whose button starts the login; a first load without one shows
`src/components/SignInPage.tsx`, as there is no page to put a banner over.
An API request answered 401 is replayed once with a renewed token, and the
banner appears when that is not possible. Any refresh failure other than a 401
is retried, because the session cookie may still be good.

**Why not redirect automatically:** the refresh runs on a timer, so the
redirect would land while someone is editing a report or writing a message, and
take the unsaved work with it. On a first load there is no work to lose, but the
redirect left a login open in tabs nobody was looking at (AUTH-006).

**Why a wrapper around `window.fetch`:** the API is called with plain `fetch`
from around thirty modules, each reading its own errors. A shared helper would
have to be adopted by all of them, and a new caller that missed it would
silently go back to showing a raw error. The wrapper lives only as long as
`AuthProvider` does, and touches only `/api/` requests carrying a bearer token.
Replaying is safe for writes too: a 401 is raised while resolving the caller,
before the route runs.

**Why the page is bound to one account:** the session cookie is shared by every
tab, so a refresh can come back holding a token for whoever signed in last.
Adopting it would send the first account's draft, or replay its write, as the
second. `/auth/refresh` therefore returns `account`, a hash of the ID token's
`(iss, sub)`; a different one is never adopted, and the banner asks for a reload
instead. It comes from the ID token because the access token may be opaque.
Without a usable ID token `account` is null: the refresh is adopted, but
nothing is replayed.

**Why the wake events:** timers do not run while a machine sleeps. The refresh
came due during sleep and ran before the network was back; the login attempted
after it failed as well, and nothing was scheduled to try again, so every later
request failed with the expired token.
