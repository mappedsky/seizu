import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import * as authClient from 'src/api/authClient';
import LoggedOut from 'src/pages/LoggedOut';

function renderAt(path: string) {
  render(
    <MemoryRouter initialEntries={[path]}>
      <LoggedOut />
    </MemoryRouter>,
  );
}

describe('LoggedOut', () => {
  afterEach(cleanup);

  it('says the session ended after a logout', () => {
    renderAt('/logged-out');
    expect(screen.getByText('You are logged out')).toBeTruthy();
  });

  it('explains an interrupted login and offers another', async () => {
    const beginLoginSpy = jest
      .spyOn(authClient, 'beginLogin')
      .mockRejectedValue(new TypeError('Failed to fetch'));
    renderAt('/logged-out?login=interrupted');
    expect(screen.getByText('Sign-in was not completed')).toBeTruthy();
    expect(beginLoginSpy).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    await waitFor(() => {
      expect(screen.getByText(/Sign-in is unavailable/)).toBeTruthy();
    });
    expect(beginLoginSpy).toHaveBeenCalledWith('/app/dashboard');
    beginLoginSpy.mockRestore();
  });
});
