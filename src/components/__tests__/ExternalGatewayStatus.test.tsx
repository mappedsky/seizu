import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import ExternalGatewayStatus from 'src/components/ExternalGatewayStatus';
import { DEFAULT_FEATURES, FeaturesContext } from 'src/features.context';
import * as connectionsModule from 'src/hooks/useChatConnections';
import type { ChatConnection } from 'src/hooks/useChatConnections';
import * as permissionsModule from 'src/hooks/usePermissions';

const PATH = '/app/toolsets/__external_github__/tools';

const notConnected: ChatConnection = {
  proxy_name: 'github',
  status: 'unknown',
  observed_at: null,
  error_code: null,
  reauthorize_url: null,
  elicitations: [],
  connectable: true,
  has_grant: false,
};

describe('ExternalGatewayStatus', () => {
  let spies: jest.SpyInstance[] = [];
  let connect: jest.Mock;
  let check: jest.Mock;

  function stubConnections(connections: ChatConnection[]) {
    connect = jest.fn().mockResolvedValue(undefined);
    check = jest.fn().mockResolvedValue(undefined);
    spies.push(
      jest.spyOn(connectionsModule, 'useChatConnections').mockReturnValue({
        connections,
        loading: false,
        error: null,
        checking: null,
        check,
        connect,
        disconnect: jest.fn(),
      }),
    );
  }

  function renderStatus(
    props: Partial<Parameters<typeof ExternalGatewayStatus>[0]> = {},
  ) {
    const onRefresh = jest.fn();
    render(
      <MemoryRouter initialEntries={[PATH]}>
        <FeaturesContext
          value={{ ...DEFAULT_FEATURES, chat: true, chat_connections: true }}
        >
          <ExternalGatewayStatus
            proxyName="github"
            authenticationRequired
            onRefresh={onRefresh}
            connectedNotice={null}
            {...props}
          />
        </FeaturesContext>
      </MemoryRouter>,
    );
    return onRefresh;
  }

  beforeEach(() => {
    spies = [
      jest.spyOn(permissionsModule, 'usePermissionState').mockReturnValue({
        hasPermission: () => true,
        loading: false,
        currentUser: null,
      }),
    ];
  });

  afterEach(() => {
    cleanup();
    spies.forEach((spy) => spy.mockRestore());
  });

  it('connects a gateway from its toolset and comes back to it', () => {
    stubConnections([notConnected]);
    renderStatus();

    expect(
      screen.getByRole('heading', { name: 'Connect your github account' }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Check connection' }),
    ).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Connect github' }));

    expect(connect).toHaveBeenCalledWith('github', PATH);
  });

  it('asks to reconnect when the gateway refused a connection it reports as healthy', () => {
    stubConnections([
      { ...notConnected, status: 'connected', has_grant: true },
    ]);
    renderStatus();

    expect(
      screen.getByRole('heading', { name: 'Reconnect your github account' }),
    ).toBeInTheDocument();
    expect(screen.getByText('Authentication required')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Reconnect github' }),
    ).toBeInTheDocument();
  });

  it('reloads the tools after checking the connection', async () => {
    stubConnections([
      { ...notConnected, status: 'authorization_required', has_grant: true },
    ]);
    const onRefresh = renderStatus();

    fireEvent.click(screen.getByRole('button', { name: 'Check connection' }));

    expect(check).toHaveBeenCalledWith('github');
    await waitFor(() => expect(onRefresh).toHaveBeenCalled());
  });

  it('sends a gateway that does not connect per user to an administrator', () => {
    stubConnections([]);
    renderStatus();

    expect(
      screen.getByRole('heading', {
        name: 'Seizu cannot authenticate to github',
      }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Ask an administrator/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
    expect(screen.queryByRole('link')).not.toBeInTheDocument();
  });

  it('names a working connection in one line and confirms a fresh one', () => {
    stubConnections([
      {
        ...notConnected,
        status: 'connected',
        has_grant: true,
        observed_at: new Date().toISOString(),
      },
    ]);
    renderStatus({ authenticationRequired: false, connectedNotice: 'github' });

    expect(screen.getByText(/Connected github/)).toBeInTheDocument();
    expect(screen.getByText('Connected')).toBeInTheDocument();
    expect(
      screen.getByRole('link', { name: 'Manage connection' }),
    ).toHaveAttribute('href', '/app/chat/connections');
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
  });
});
