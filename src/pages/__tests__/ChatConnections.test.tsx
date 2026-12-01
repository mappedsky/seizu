import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import { FeaturesContext } from 'src/features.context';
import * as permissions from 'src/hooks/usePermissions';
import ChatConnections from 'src/pages/ChatConnections';

const connection = {
  proxy_name: 'gateway',
  status: 'authorization_required',
  observed_at: '2026-09-07T00:00:00+00:00',
  error_code: 'authorization_required',
  reauthorize_url: 'https://gateway.test/accounts',
};

function renderPage(
  token: string | null = 'browser-token',
  connectionsEnabled = true,
  path = '/app/chat/connections',
) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <FeaturesContext.Provider
        value={{
          chat: true,
          chat_schedules: true,
          chat_connections: connectionsEnabled,
        }}
      >
        <AuthConfigContext.Provider
          value={{ auth_required: true, oidc: null, loaded: true }}
        >
          <AuthContext.Provider
            value={{ accessToken: token, isLoading: false }}
          >
            <ChatConnections />
          </AuthContext.Provider>
        </AuthConfigContext.Provider>
      </FeaturesContext.Provider>
    </MemoryRouter>,
  );
}

describe('Chat connections', () => {
  const originalFetch = global.fetch;
  let permissionSpy: jest.SpyInstance;
  let fetchMock: jest.Mock;

  beforeEach(() => {
    permissionSpy = jest
      .spyOn(permissions, 'usePermissionState')
      .mockReturnValue({
        hasPermission: () => true,
        loading: false,
        currentUser: null,
      });
    fetchMock = jest.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ connections: [connection] }),
    });
    global.fetch = fetchMock;
  });

  afterEach(() => {
    cleanup();
    permissionSpy.mockRestore();
    global.fetch = originalFetch;
  });

  it('shows the gateway link and checks recovery with authenticated CSRF protection', async () => {
    renderPage();
    expect(screen.queryByText(/Experimental/)).not.toBeInTheDocument();
    expect(
      await screen.findByRole('link', { name: 'Reauthorize' }),
    ).toHaveAttribute('href', 'https://gateway.test/accounts');
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        ...connection,
        status: 'connected',
        error_code: null,
      }),
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check connection' }));
    // The checked gateway moves out of "Needs your action" into "Connected".
    const healthy = await screen.findByRole('region', { name: /Connected/ });
    expect(
      within(healthy).getByText('Connected', { selector: 'span' }),
    ).toBeInTheDocument();
    expect(within(healthy).getByText('gateway')).toBeInTheDocument();
    expect(
      screen.queryByRole('region', { name: /Needs your action/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: 'Reauthorize' }),
    ).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenLastCalledWith(
      '/api/v1/chat/connections/gateway/check',
      expect.objectContaining({
        method: 'POST',
        headers: { Authorization: 'Bearer browser-token', 'X-Seizu-Csrf': '1' },
      }),
    );
  });

  it('directs service failures to an administrator without offering user consent', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        connections: [
          { ...connection, status: 'service_authentication_failed' },
        ],
      }),
    });
    renderPage();
    expect(await screen.findByText(/Ask an administrator/)).toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: 'Reauthorize' }),
    ).not.toBeInTheDocument();
  });

  it('keeps the durable status visible when checking fails', async () => {
    renderPage();
    await screen.findByText('Reauthorization required');
    fetchMock.mockResolvedValueOnce({ ok: false });
    fireEvent.click(screen.getByRole('button', { name: 'Check connection' }));
    expect(
      await screen.findByText('Could not check the connection.'),
    ).toBeInTheDocument();
    expect(screen.getByText('Reauthorization required')).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole('button', { name: 'Check connection' }),
      ).not.toBeDisabled(),
    );
  });

  it('does not request connections without chat permission', () => {
    permissionSpy.mockReturnValue({
      hasPermission: () => false,
      loading: false,
      currentUser: null,
    });
    renderPage();
    expect(
      screen.getByText('Chat connections are unavailable.'),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('does not request connections when no gateway is configured', () => {
    renderPage('browser-token', false);
    expect(
      screen.getByText('Chat connections are unavailable.'),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('waits for a browser access token', () => {
    renderPage(null);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the gateway explanation and destination without automatically navigating', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        connections: [
          {
            ...connection,
            status: 'interaction_required',
            elicitations: [
              {
                elicitation_id: 'opaque',
                url: 'https://gateway.test/connect?nonce=private',
                message: '<script>Connect your account</script>',
              },
            ],
          },
        ],
      }),
    });
    renderPage();
    const link = await screen.findByRole('link', { name: 'Open gateway.test' });
    expect(link).toHaveAttribute(
      'href',
      'https://gateway.test/connect?nonce=private',
    );
    expect(link).toHaveAttribute('rel', 'noopener noreferrer');
    expect(
      screen.getByText('<script>Connect your account</script>'),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: 'Reauthorize' }),
    ).not.toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('explains how to recover when elicitation links have expired or were rejected', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        connections: [
          { ...connection, status: 'interaction_required', elicitations: [] },
        ],
      }),
    });
    renderPage();
    expect(
      await screen.findByText(/No current approved link/),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('link', { name: /Open gateway/ }),
    ).not.toBeInTheDocument();
  });

  // This page is where someone follows a gateway's authorization link and comes
  // back, so the way back has to be to the conversation that sent them, not to
  // a landing that has forgotten it.
  it('returns to the conversation it was opened from', async () => {
    renderPage('browser-token', true, '/app/chat/connections?from=thread-42');

    expect(
      await screen.findByRole('link', { name: 'Back to chat' }),
    ).toHaveAttribute('href', '/app/chat/thread-42');
  });

  it('returns to the landing when it was reached directly', async () => {
    renderPage();

    expect(
      await screen.findByRole('link', { name: 'Back to chat' }),
    ).toHaveAttribute('href', '/app/chat');
  });

  const oauthConnection = {
    proxy_name: 'deps',
    status: 'unknown',
    observed_at: null,
    error_code: null,
    reauthorize_url: null,
    elicitations: [],
    connectable: true,
    has_grant: false,
  };

  it('connects a user_oauth gateway by sending the browser to its authorization URL', async () => {
    fetchMock.mockImplementation(async (url: string) => ({
      ok: true,
      json: async () =>
        url.endsWith('/connect')
          ? { authorization_url: 'https://deps.gateway.test/authorize?x=1' }
          : { connections: [oauthConnection] },
    }));
    const assignMock = jest.fn();
    const originalLocation = window.location;
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: { ...originalLocation, assign: assignMock },
    });
    try {
      renderPage();
      expect(await screen.findByText('Not connected')).toBeInTheDocument();
      expect(
        screen.queryByRole('button', { name: 'Check connection' }),
      ).not.toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: 'Connect' }));
      await waitFor(() =>
        expect(assignMock).toHaveBeenCalledWith(
          'https://deps.gateway.test/authorize?x=1',
        ),
      );
      const [url, init] = fetchMock.mock.calls.find(([called]) =>
        String(called).endsWith('/connect'),
      );
      expect(url).toBe('/api/v1/chat/connections/deps/connect');
      expect(init.method).toBe('POST');
      expect(init.headers).toMatchObject({
        'X-Seizu-Csrf': '1',
        Authorization: 'Bearer browser-token',
      });
    } finally {
      Object.defineProperty(window, 'location', {
        configurable: true,
        value: originalLocation,
      });
    }
  });

  it('disconnects a connected user_oauth gateway', async () => {
    fetchMock.mockImplementation(async () => ({
      ok: true,
      json: async () => ({
        connections: [
          { ...oauthConnection, status: 'connected', has_grant: true },
        ],
      }),
    }));
    renderPage();
    expect(
      await screen.findByRole('region', { name: /Connected/ }),
    ).toHaveTextContent('Connected');
    // A healthy connection keeps reconnecting and disconnecting in its menu.
    fireEvent.click(
      screen.getByRole('button', { name: 'More actions for deps' }),
    );
    expect(
      screen.getByRole('menuitem', { name: 'Reconnect' }),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole('menuitem', { name: 'Disconnect' }));
    expect(await screen.findByText('Not connected')).toBeInTheDocument();
    const [url, init] = fetchMock.mock.calls.find(([called]) =>
      String(called).endsWith('/grant'),
    );
    expect(url).toBe('/api/v1/chat/connections/deps/grant');
    expect(init.method).toBe('DELETE');
    expect(init.headers).toMatchObject({ 'X-Seizu-Csrf': '1' });
  });

  it('files the gateways waiting on the user ahead of healthy ones', async () => {
    fetchMock.mockResolvedValueOnce({
      ok: true,
      json: async () => ({
        connections: [
          {
            ...oauthConnection,
            proxy_name: 'healthy',
            status: 'connected',
            has_grant: true,
          },
          { ...oauthConnection, proxy_name: 'fresh' },
        ],
      }),
    });
    renderPage();
    const action = await screen.findByRole('region', {
      name: /Needs your action/,
    });
    const healthy = screen.getByRole('region', { name: /Connected/ });
    expect(action).toHaveTextContent('fresh');
    expect(healthy).toHaveTextContent('healthy');
    expect(
      action.compareDocumentPosition(healthy) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(
      screen.queryByRole('button', { name: 'More actions for fresh' }),
    ).not.toBeInTheDocument();
  });

  it('reports the result of a connection attempt from the callback', async () => {
    renderPage('browser-token', true, '/app/chat/connections?connected=deps');
    expect(await screen.findByText(/Connected deps/)).toBeInTheDocument();
    cleanup();
    renderPage(
      'browser-token',
      true,
      '/app/chat/connections?connect_error=no_refresh_token',
    );
    expect(
      await screen.findByText(/did not grant offline access/),
    ).toBeInTheDocument();
  });
});
