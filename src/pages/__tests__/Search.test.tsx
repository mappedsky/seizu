import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import * as permissions from 'src/hooks/usePermissions';
import Search from 'src/pages/Search';

const report = {
  report_id: 'r1',
  name: 'CVEs by repository',
  current_version: 2,
  created_at: '2026-01-01T00:00:00+00:00',
  updated_at: '2026-01-01T00:00:00+00:00',
  created_by: 'u1',
  updated_by: null,
  access: { scope: 'public' },
};

const response = {
  query: 'werkzeug',
  results: [
    {
      report,
      score: 0.6,
      matches: [
        { kind: 'name', heading: null, snippet: 'CVEs by repository' },
        {
          kind: 'cypher',
          heading: 'Vulnerable packages',
          snippet: "MATCH (p {name: 'werkzeug'}) RETURN p",
        },
      ],
    },
  ],
};

function Location() {
  const location = useLocation();
  return <div data-testid="location">{location.search}</div>;
}

function renderAt(path: string) {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <AuthConfigContext
        value={{ auth_required: true, oidc: null, loaded: true }}
      >
        <AuthContext value={{ accessToken: 'token', isLoading: false }}>
          <Routes>
            <Route
              path="/app/search"
              element={
                <>
                  <Search />
                  <Location />
                </>
              }
            />
          </Routes>
        </AuthContext>
      </AuthConfigContext>
    </MemoryRouter>,
  );
}

describe('Search', () => {
  const originalFetch = global.fetch;
  let permissionSpy: jest.SpyInstance;
  let fetchMock: jest.Mock;
  let granted: Set<string>;

  beforeEach(() => {
    granted = new Set(['reports:read']);
    permissionSpy = jest
      .spyOn(permissions, 'usePermissionState')
      .mockImplementation(() => ({
        hasPermission: (permission: string) => granted.has(permission),
        loading: false,
        currentUser: null,
      }));
    fetchMock = jest.fn(() =>
      Promise.resolve({ ok: true, status: 200, json: async () => response }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  afterEach(() => {
    cleanup();
    permissionSpy.mockRestore();
    global.fetch = originalFetch;
  });

  it('shows matching reports with where each one matched', async () => {
    renderAt('/app/search?q=werkzeug');
    const link = await screen.findByRole('link', {
      name: 'CVEs by repository',
    });
    expect(link).toHaveAttribute('href', '/app/reports/r1');
    expect(screen.getByText('Query')).toBeInTheDocument();
    expect(screen.getByText('Vulnerable packages')).toBeInTheDocument();
    expect(
      screen.getByText("MATCH (p {name: 'werkzeug'}) RETURN p"),
    ).toBeInTheDocument();
    const [url] = fetchMock.mock.calls[0] as [string];
    expect(url).toBe('/api/v1/search/reports?query=werkzeug&limit=25');
  });

  it('searches nothing until there is a query, then puts it in the URL', async () => {
    renderAt('/app/search');
    expect(screen.getByText(/Words match as prefixes/)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('textbox', { name: 'Search reports' }), {
      target: { value: '  werkzeug ' },
    });
    fireEvent.submit(screen.getByRole('search'));
    expect(screen.getByTestId('location')).toHaveTextContent('?q=werkzeug');
    expect(
      await screen.findByRole('link', { name: 'CVEs by repository' }),
    ).toBeInTheDocument();
  });

  it('says so when nothing matches', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({ query: 'zzz', results: [] }),
      }),
    );
    renderAt('/app/search?q=zzz');
    expect(await screen.findByText(/No reports match/)).toBeInTheDocument();
  });

  it('explains a search that timed out', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({ ok: false, status: 503, json: async () => ({}) }),
    );
    renderAt('/app/search?q=the');
    expect(await screen.findByText(/took too long/)).toBeInTheDocument();
  });

  it('fetches nothing for a user who cannot read reports', () => {
    granted = new Set();
    renderAt('/app/search?q=werkzeug');
    expect(
      screen.getByText('You do not have access to reports.'),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
