import { useState } from 'react';
import { Alert, Button, Snackbar } from '@mui/material';
import { beginLogin } from 'src/api/authClient';
import { DASHBOARD_NAVBAR_HEIGHT } from 'src/components/dashboardLayoutConstants';
import { currentPath } from 'src/utils/currentPath';

export type SessionProblem = 'expired' | 'account-changed';

/** Says why the page can no longer act for its user, over a page that is left
 *  as it was, and offers the way on: a login that returns to it, or a reload
 *  as the account another tab signed in with. */
function SessionExpiredBanner({ problem }: { problem: SessionProblem }) {
  const [signingIn, setSigningIn] = useState(false);
  const [failed, setFailed] = useState(false);

  const signIn = async () => {
    setSigningIn(true);
    setFailed(false);
    try {
      const { authorize_url } = await beginLogin(currentPath());
      window.location.assign(authorize_url);
    } catch {
      setFailed(true);
      setSigningIn(false);
    }
  };

  const accountChanged = problem === 'account-changed';
  let message =
    'Your session has expired. Copy any unsaved changes, then sign in again to continue.';
  if (accountChanged) {
    message =
      'A different account signed in from another tab. Copy any unsaved changes, then reload to continue as that account.';
  } else if (failed) {
    message = 'Sign-in is unavailable right now. Try again in a moment.';
  }

  return (
    <Snackbar
      open
      anchorOrigin={{ vertical: 'top', horizontal: 'center' }}
      sx={{ mt: `${DASHBOARD_NAVBAR_HEIGHT}px` }}
    >
      <Alert
        severity="warning"
        elevation={6}
        action={
          <Button
            color="inherit"
            size="small"
            disabled={signingIn}
            onClick={() =>
              accountChanged ? window.location.reload() : void signIn()
            }
            sx={{ whiteSpace: 'nowrap' }}
          >
            {accountChanged ? 'Reload' : 'Sign in again'}
          </Button>
        }
      >
        {message}
      </Alert>
    </Snackbar>
  );
}

export default SessionExpiredBanner;
