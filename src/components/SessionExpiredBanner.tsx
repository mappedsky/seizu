import { useState } from 'react';
import { Alert, Button, Snackbar } from '@mui/material';
import { beginLogin } from 'src/api/authClient';
import { DASHBOARD_NAVBAR_HEIGHT } from 'src/components/dashboardLayoutConstants';
import { currentPath } from 'src/utils/currentPath';

/** Says the session has expired, over a page that is left as it was, and
 *  offers a login that returns to it. */
function SessionExpiredBanner() {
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
            onClick={() => void signIn()}
            sx={{ whiteSpace: 'nowrap' }}
          >
            Sign in again
          </Button>
        }
      >
        {failed
          ? 'Sign-in is unavailable right now. Try again in a moment.'
          : 'Your session has expired. Copy any unsaved changes, then sign in again to continue.'}
      </Alert>
    </Snackbar>
  );
}

export default SessionExpiredBanner;
