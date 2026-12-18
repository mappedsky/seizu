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
import GraphSync from 'src/pages/GraphSync';

const reports = {
  dataset: 'reports',
  title: 'Reports',
  description: 'Public reports.',
  enabled: false,
  read_permission: 'reports:read',
  labels: ['SeizuReport'],
  synced: ['Public reports only, current version only'],
  never_synced: ['Private reports (drafts), whoever owns them'],
};

const status = {
  pending_events: 2,
  reconcile_interval_seconds: 3600,
  graph_readers: ['seizu-editor', 'seizu-admin'],
  datasets: [reports],
};

function renderPage(featureEnabled = true) {
  return render(
    <MemoryRouter initialEntries={['/app/graph-sync']}>
      <FeaturesContext.Provider
        value={{
          chat: false,
          chat_schedules: false,
          chat_connections: false,
          graph_sync: featureEnabled,
        }}
      >
        <AuthConfigContext.Provider
          value={{ auth_required: true, oidc: null, loaded: true }}
        >
          <AuthContext.Provider
            value={{ accessToken: 'token', isLoading: false }}
          >
            <GraphSync />
          </AuthContext.Provider>
        </AuthConfigContext.Provider>
      </FeaturesContext.Provider>
    </MemoryRouter>,
  );
}

describe('Graph sync', () => {
  const originalFetch = global.fetch;
  let permissionSpy: jest.SpyInstance;
  let fetchMock: jest.Mock;
  let granted: Set<string>;

  beforeEach(() => {
    granted = new Set(['graph_sync:read', 'graph_sync:write']);
    permissionSpy = jest
      .spyOn(permissions, 'usePermissionState')
      .mockImplementation(() => ({
        hasPermission: (permission: string) => granted.has(permission),
        loading: false,
        currentUser: null,
      }));
    fetchMock = jest.fn((url: string, init?: RequestInit) => {
      if (init?.method === 'PUT') {
        return Promise.resolve({
          ok: true,
          json: async () => ({ ...reports, enabled: true }),
        });
      }
      if (url === '/api/v1/graph-sync') {
        return Promise.resolve({ ok: true, json: async () => status });
      }
      return Promise.resolve({
        ok: false,
        status: 404,
        json: async () => ({}),
      });
    });
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  afterEach(() => {
    cleanup();
    permissionSpy.mockRestore();
    global.fetch = originalFetch;
  });

  it('shows what each dataset syncs and who can read the graph', async () => {
    renderPage();
    expect(
      await screen.findByText('Public reports only, current version only'),
    ).toBeInTheDocument();
    expect(
      screen.getByText('Private reports (drafts), whoever owns them'),
    ).toBeInTheDocument();
    expect(screen.getByText(/seizu-editor, seizu-admin/)).toBeInTheDocument();
    expect(screen.getByText('2 changes waiting to sync.')).toBeInTheDocument();
  });

  it('shows a disabled dataset as purge pending until a purge confirms it', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({
        ok: true,
        json: async () => ({
          ...status,
          datasets: [{ ...reports, purge_pending: true, node_count: 12 }],
        }),
      }),
    );
    renderPage();
    expect(await screen.findByText('Purge pending')).toBeInTheDocument();
    expect(screen.queryByText('Off')).not.toBeInTheDocument();
  });

  it('will not enable a dataset until the exposure is acknowledged', async () => {
    renderPage();
    fireEvent.click(await screen.findByRole('button', { name: 'Enable' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('seizu-editor')).toBeInTheDocument();
    const confirm = within(dialog).getByRole('button', { name: 'Enable' });
    expect(confirm).toBeDisabled();

    fireEvent.click(within(dialog).getByRole('checkbox'));
    expect(confirm).toBeEnabled();
    fireEvent.click(confirm);

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/graph-sync/datasets/reports',
        expect.objectContaining({ method: 'PUT' }),
      ),
    );
    const put = fetchMock.mock.calls.find(
      ([, init]) => (init as RequestInit | undefined)?.method === 'PUT',
    );
    const init = put?.[1] as RequestInit;
    expect(JSON.parse(init.body as string)).toEqual({
      enabled: true,
      acknowledge_exposure: true,
    });
    expect((init.headers as Record<string, string>)['X-Seizu-Csrf']).toBe('1');
  });

  it('hides the switches from a user who can only read', async () => {
    granted = new Set(['graph_sync:read']);
    renderPage();
    expect(await screen.findByText('Reports')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Enable' }),
    ).not.toBeInTheDocument();
  });

  it('fetches nothing while the feature is off', async () => {
    renderPage(false);
    expect(
      await screen.findByText('Graph sync is not enabled on this deployment.'),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
