# AUTH-006 — A login the callback cannot match ends on a page, not in a retry

**Applies to:** `reporting/routes/auth.py`,
`reporting/services/oauth_state_cookie.py`, `src/pages/LoggedOut.tsx`

A callback whose state cookie is missing, expired or from another login
redirects to `/logged-out?login=interrupted`, which says so and offers a
**Sign in** button. The state cookie lasts an hour.

**Why an hour:** a login page can sit in a tab nobody is looking at. Under the
earlier five minutes, a login finished 17 minutes later was refused
with a bare JSON error. The cookie is encrypted and HttpOnly, and useless
without the matching one-time code.

**Why not start the login again automatically:** the identity provider usually
still has its own session and would answer at once, so a browser that never
returns the state cookie would redirect forever.
