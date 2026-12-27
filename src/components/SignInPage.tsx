import { Alert, Box, Button, Container, Typography } from '@mui/material';
import PageTitle from 'src/components/PageTitle';
import { SIGN_IN_UNAVAILABLE, useSignIn } from 'src/hooks/useSignIn';

interface SignInPageProps {
  documentTitle: string;
  title: string;
  message: string;
  /** The same-origin path the login comes back to, read when it starts. */
  returnTo: () => string;
}

/** A whole page offering a login. It never starts one by itself (AUTH-006). */
function SignInPage({
  documentTitle,
  title,
  message,
  returnTo,
}: SignInPageProps) {
  const { signIn, signingIn, failed } = useSignIn();

  return (
    <>
      <PageTitle>{documentTitle}</PageTitle>
      <Box
        component="main"
        sx={{
          backgroundColor: 'background.default',
          display: 'flex',
          flexDirection: 'column',
          minHeight: '100vh',
          justifyContent: 'center',
        }}
      >
        <Container maxWidth="sm">
          <Typography
            align="center"
            color="textPrimary"
            component="h1"
            variant="h2"
          >
            {title}
          </Typography>
          <Typography
            align="center"
            color="text.secondary"
            variant="body1"
            sx={{ mt: 2 }}
          >
            {message}
          </Typography>
          {failed && (
            <Alert severity="error" sx={{ mt: 3 }}>
              {SIGN_IN_UNAVAILABLE}
            </Alert>
          )}
          <Box sx={{ display: 'flex', justifyContent: 'center', mt: 4 }}>
            <Button
              variant="contained"
              disabled={signingIn}
              onClick={() => void signIn(returnTo())}
            >
              Sign in
            </Button>
          </Box>
        </Container>
      </Box>
    </>
  );
}

export default SignInPage;
