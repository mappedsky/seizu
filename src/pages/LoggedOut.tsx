import { useSearchParams } from 'react-router-dom';
import SignInPage from 'src/components/SignInPage';

const landing = () => '/app/dashboard';

/** Where a logout ends, and where the server sends a login it could not match
 *  to one in progress (`?login=interrupted`). */
function LoggedOut() {
  const [searchParams] = useSearchParams();

  if (searchParams.get('login') === 'interrupted') {
    return (
      <SignInPage
        documentTitle="Sign in | Seizu"
        title="Sign-in was not completed"
        message="It took too long, or another tab started a newer one. Sign in again to continue."
        returnTo={landing}
      />
    );
  }
  return (
    <SignInPage
      documentTitle="Logged out | Seizu"
      title="You are logged out"
      message="Your Seizu session has ended."
      returnTo={landing}
    />
  );
}

export default LoggedOut;
