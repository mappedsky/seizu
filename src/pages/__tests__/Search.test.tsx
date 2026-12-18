import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import * as permissions from 'src/hooks/usePermissions';
import {
  searchLocationState,
  searchQueryFromState,
} from 'src/hooks/useReportSearch';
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
  return (
    <div data-testid="location">
      {location.pathname + location.search + JSON.stringify(location.state)}
    </div>
  );
}

function renderAt(query?: string) {
  const entry = {
    pathname: '/app/search',
    state: query === undefined ? null : searchLocationState(query),
  };
  return render(
    <MemoryRouter initialEntries={[entry]}>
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
    renderAt('werkzeug');
    const link = await screen.findByRole('link', {
      name: 'CVEs by repository',
    });
    expect(link).toHaveAttribute('href', '/app/reports/r1');
    expect(screen.getByText('Query')).toBeInTheDocument();
    expect(screen.getByText('Vulnerable packages')).toBeInTheDocument();
    expect(
      screen.getByText("MATCH (p {name: 'werkzeug'}) RETURN p"),
    ).toBeInTheDocument();
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/search/reports');
    expect(init.method).toBe('POST');
    expect(init.headers).toMatchObject({ 'X-Seizu-Csrf': '1' });
    expect(JSON.parse(init.body as string)).toEqual({
      query: 'werkzeug',
      limit: 25,
    });
  });

  it('searches nothing until there is a query, and never puts it in the URL', async () => {
    renderAt();
    expect(screen.getByText(/Words match as prefixes/)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('textbox', { name: 'Search reports' }), {
      target: { value: '  werkzeug ' },
    });
    fireEvent.submit(screen.getByRole('search'));
    expect(
      await screen.findByRole('link', { name: 'CVEs by repository' }),
    ).toBeInTheDocument();
    // History holds an opaque key; the terms stay in this page's memory.
    const shown = screen.getByTestId('location').textContent ?? '';
    expect(shown).toMatch(/^\/app\/search\{"searchKey":"[0-9a-f-]{36}"\}$/);
    expect(shown).not.toContain('werkzeug');
    const state = JSON.parse(shown.slice('/app/search'.length)) as unknown;
    expect(searchQueryFromState(state)).toBe('werkzeug');
    // Nor in the title, which browsers keep in history.
    expect(document.title).toBe('Search | Seizu');
  });

  it('shows an empty search for a history entry whose terms are gone', () => {
    // As after a reload or a browser restart: the key outlives the memory.
    render(
      <MemoryRouter
        initialEntries={[
          { pathname: '/app/search', state: { searchKey: 'forgotten' } },
        ]}
      >
        <AuthConfigContext
          value={{ auth_required: true, oidc: null, loaded: true }}
        >
          <AuthContext value={{ accessToken: 'token', isLoading: false }}>
            <Routes>
              <Route path="/app/search" element={<Search />} />
            </Routes>
          </AuthContext>
        </AuthConfigContext>
      </MemoryRouter>,
    );
    expect(screen.getByText(/Words match as prefixes/)).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('says so when nothing matches', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({ query: 'zzz', results: [] }),
      }),
    );
    renderAt('zzz');
    expect(await screen.findByText(/No reports match/)).toBeInTheDocument();
  });

  it('explains a search that timed out', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({ ok: false, status: 503, json: async () => ({}) }),
    );
    renderAt('the');
    expect(await screen.findByText(/took too long/)).toBeInTheDocument();
  });

  it('fetches nothing for a user who cannot read reports', () => {
    granted = new Set();
    renderAt('werkzeug');
    expect(
      screen.getByText('You do not have access to reports.'),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
