import { useContext, useState } from 'react';
import { beginLogin } from 'src/api/authClient';
import { AuthConfigContext } from 'src/authConfig.context';

export const SIGN_IN_UNAVAILABLE =
  'Sign-in is unavailable right now. Try again in a moment.';

/** Leave for the identity provider's login, which comes back to a path.
 *  Without authentication there is no login, so it goes to the path itself. */
export function useSignIn(): {
  signIn: (returnTo: string) => Promise<void>;
  signingIn: boolean;
  failed: boolean;
} {
  const { auth_required } = useContext(AuthConfigContext);
  const [signingIn, setSigningIn] = useState(false);
  const [failed, setFailed] = useState(false);

  const signIn = async (returnTo: string) => {
    setSigningIn(true);
    setFailed(false);
    try {
      const target = auth_required
        ? (await beginLogin(returnTo)).authorize_url
        : returnTo;
      window.location.assign(target);
      // Still here if the user cancels leaving a page with unsaved changes.
      setSigningIn(false);
    } catch {
      setFailed(true);
      setSigningIn(false);
    }
  };

  return { signIn, signingIn, failed };
}
