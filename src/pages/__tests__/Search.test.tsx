import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from '@testing-library/react';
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
  return (
    <div data-testid="location">
      {location.pathname + location.search + JSON.stringify(location.state)}
    </div>
  );
}

function renderAt(query?: string) {
  const entry = {
    pathname: '/app/search',
    state: query === undefined ? null : { query },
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
    expect(
      screen.getByText(/also matches the longer words/),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
    fireEvent.change(screen.getByRole('textbox', { name: 'Search reports' }), {
      target: { value: '  werkzeug ' },
    });
    fireEvent.submit(screen.getByRole('search'));
    expect(screen.getByTestId('location')).toHaveTextContent(
      '/app/search{"query":"werkzeug"}',
    );
    expect(
      await screen.findByRole('link', { name: 'CVEs by repository' }),
    ).toBeInTheDocument();
  });

  it('marks the words that matched', async () => {
    const marked = {
      query: 'cve',
      results: [
        {
          report: { ...report, name: 'CVEs' },
          score: 1,
          matches: [
            {
              kind: 'name',
              heading: null,
              snippet: 'CVEs',
              segments: [{ text: 'CVEs', matched: true }],
            },
            {
              kind: 'caption',
              heading: 'Table',
              snippet: 'Open **CVEs** by repo',
              segments: [
                { text: 'Open **', matched: false },
                { text: 'CVEs', matched: true },
                { text: '** by repo', matched: false },
              ],
            },
          ],
        },
      ],
    };
    fetchMock.mockImplementation(() =>
      Promise.resolve({ ok: true, status: 200, json: async () => marked }),
    );
    renderAt('cve');
    const link = await screen.findByRole('link', { name: 'CVEs' });
    expect(link.querySelector('mark')).toHaveTextContent('CVEs');
    expect(screen.getByRole('status')).toHaveTextContent(
      '1 report matches “cve”',
    );
    const caption = screen.getByText('Panel').closest('li') as HTMLElement;
    expect(within(caption).getByText('CVEs').tagName).toBe('MARK');
  });

  it('shows the lines of a query around its match until expanded', async () => {
    const lines = [
      'MATCH (r:Repo)',
      'WITH r',
      'MATCH (c:CVE)',
      'RETURN c',
      'LIMIT 10',
    ];
    const code = {
      query: 'cve',
      results: [
        {
          report,
          score: 1,
          matches: [
            {
              kind: 'cypher',
              heading: 'q',
              snippet: lines.join('\n'),
              segments: [
                {
                  text: `${lines.slice(0, 2).join('\n')}\nMATCH (c:`,
                  matched: false,
                },
                { text: 'CVE', matched: true },
                { text: `)\n${lines.slice(3).join('\n')}`, matched: false },
              ],
            },
          ],
        },
      ],
    };
    fetchMock.mockImplementation(() =>
      Promise.resolve({ ok: true, status: 200, json: async () => code }),
    );
    renderAt('cve');
    const expand = await screen.findByRole('button', {
      name: 'Show all 5 lines',
    });
    expect(screen.queryByText('MATCH (r:Repo)')).not.toBeInTheDocument();
    expect(screen.getByText('WITH r')).toBeInTheDocument();
    expect(screen.getByText('RETURN c')).toBeInTheDocument();
    expect(screen.queryByText('LIMIT 10')).not.toBeInTheDocument();
    fireEvent.click(expand);
    expect(screen.getByText('MATCH (r:Repo)')).toBeInTheDocument();
    expect(screen.getByText('LIMIT 10')).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Show matching lines only' }),
    ).toHaveAttribute('aria-expanded', 'true');
  });

  it('names the space of a filed report only for users who may read spaces', async () => {
    const filed = {
      ...response,
      results: [
        { ...response.results[0], report: { ...report, space_id: 's1' } },
      ],
    };
    fetchMock.mockImplementation((url: string) =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: async () =>
          url === '/api/v1/spaces'
            ? { spaces: [{ space_id: 's1', name: 'Cloud estate' }] }
            : filed,
      }),
    );
    renderAt('werkzeug');
    await screen.findByRole('link', { name: 'CVEs by repository' });
    expect(screen.queryByText('Cloud estate')).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([url]) => url)).not.toContain(
      '/api/v1/spaces',
    );
    cleanup();

    granted = new Set(['reports:read', 'spaces:read']);
    renderAt('werkzeug');
    expect(await screen.findByText('Cloud estate')).toBeInTheDocument();
  });

  it('searches for an example from the empty page', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({ ...response, query: 'cve' }),
      }),
    );
    renderAt();
    fireEvent.click(screen.getByRole('button', { name: 'Search for cve' }));
    expect(screen.getByTestId('location')).toHaveTextContent(
      '/app/search{"query":"cve"}',
    );
    expect(await screen.findByText(/report matches/)).toBeInTheDocument();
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
