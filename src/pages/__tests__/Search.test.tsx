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

const NOW = '2026-01-01T00:00:00+00:00';

const report = {
  report_id: 'r1',
  name: 'CVEs by repository',
  current_version: 2,
  created_at: NOW,
  updated_at: NOW,
  created_by: 'u1',
  updated_by: null,
  access: { scope: 'public' },
};

const reportHit = {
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
};

function resource(
  kind: string,
  section: string,
  id: string,
  extra: Record<string, unknown> = {},
) {
  return {
    kind,
    section,
    id,
    name: id,
    name_segments: [],
    parent_id: null,
    parent_name: null,
    snippet: null,
    segments: [],
    enabled: true,
    updated_at: NOW,
    updated_by: null,
    score: 1,
    ...extra,
  };
}

interface Answer {
  sections?: string[];
  reports?: unknown[];
  resources?: unknown[];
  truncated?: string[];
}

/** Answers every search for whatever was asked, and the spaces list. */
function serve(answer: Answer = {}) {
  return jest.fn((url: string, init?: RequestInit) => {
    const body =
      url === '/api/v1/spaces'
        ? { spaces: [{ space_id: 's1', name: 'Cloud estate' }] }
        : {
            query: JSON.parse(String(init?.body ?? '{}')).query,
            sections: answer.sections ?? ['reports'],
            reports: answer.reports ?? [reportHit],
            resources: answer.resources ?? [],
            truncated: answer.truncated ?? [],
          };
    return Promise.resolve({ ok: true, status: 200, json: async () => body });
  });
}

function Location() {
  const location = useLocation();
  return (
    <div data-testid="location">
      {location.pathname + location.search + JSON.stringify(location.state)}
    </div>
  );
}

function renderAt(query?: string, section?: string) {
  const entry = {
    pathname: '/app/search',
    state: query === undefined ? null : { query, section },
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

  const respond = (answer: Answer) => {
    fetchMock = serve(answer);
    global.fetch = fetchMock as unknown as typeof fetch;
  };

  beforeEach(() => {
    granted = new Set(['reports:read']);
    permissionSpy = jest
      .spyOn(permissions, 'usePermissionState')
      .mockImplementation(() => ({
        hasPermission: (permission: string) => granted.has(permission),
        loading: false,
        currentUser: null,
      }));
    respond({});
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
    expect(url).toBe('/api/v1/search');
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
    fireEvent.change(screen.getByRole('textbox', { name: 'Search' }), {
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
    respond({
      reports: [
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
    });
    renderAt('cve');
    const link = await screen.findByRole('link', { name: 'CVEs' });
    expect(link.querySelector('mark')).toHaveTextContent('CVEs');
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
    respond({
      reports: [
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
    });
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

  it('names the space of a filed report only when spaces were searched', async () => {
    const filed = [{ ...reportHit, report: { ...report, space_id: 's1' } }];
    respond({ reports: filed });
    renderAt('werkzeug');
    await screen.findByRole('link', { name: 'CVEs by repository' });
    expect(screen.queryByText('Cloud estate')).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.map(([url]) => url)).not.toContain(
      '/api/v1/spaces',
    );
    cleanup();

    granted = new Set(['reports:read', 'spaces:read']);
    respond({ reports: filed, sections: ['reports', 'spaces'] });
    renderAt('werkzeug');
    expect(await screen.findByText('Cloud estate')).toBeInTheDocument();
  });

  it('groups every section on the All tab, with a count on each tab', async () => {
    granted = new Set(['reports:read', 'workflows:read', 'toolsets:read']);
    respond({
      sections: ['reports', 'workflows', 'toolsets'],
      resources: [
        ...['w1', 'w2', 'w3', 'w4', 'w5', 'w6'].map((id) =>
          resource('workflow', 'workflows', id),
        ),
      ],
      truncated: ['workflows'],
    });
    renderAt('cve');
    expect(
      await screen.findByRole('tab', { name: 'Workflows 6+' }),
    ).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'All 7+' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(screen.getByRole('tab', { name: 'Toolsets 0' })).toBeInTheDocument();
    // The All tab shows the best five of a section, and offers the rest.
    const workflows = screen.getByRole('region', { name: 'Workflows' });
    expect(within(workflows).getAllByRole('link')).toHaveLength(5);
    expect(
      screen.queryByRole('region', { name: 'Toolsets' }),
    ).not.toBeInTheDocument();
    fireEvent.click(
      within(workflows).getByRole('button', { name: 'See all workflows' }),
    );
    expect(screen.getByRole('tab', { name: 'Workflows 6+' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(screen.getAllByRole('link', { name: /^w\d$/ })).toHaveLength(6);
    expect(screen.getByText(/Showing the best 6/)).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(
      '{"query":"cve","section":"workflows"}',
    );
    // Switching tabs reads the results already loaded.
    const searches = fetchMock.mock.calls.filter(
      ([url]) => url === '/api/v1/search',
    );
    expect(searches).toHaveLength(1);
  });

  it('opens on the tab kept in history, and says when a tab has nothing', async () => {
    granted = new Set(['reports:read', 'toolsets:read']);
    respond({ sections: ['reports', 'toolsets'] });
    renderAt('cve', 'toolsets');
    expect(
      await screen.findByText('No toolsets or tools match “cve”.'),
    ).toBeInTheDocument();
  });

  it('links each record to where it is shown', async () => {
    granted = new Set(['toolsets:read', 'tools:read', 'plugins:read']);
    respond({
      sections: ['toolsets', 'plugins'],
      reports: [],
      resources: [
        resource('tool', 'toolsets', 'tool1', {
          name: 'get_cve',
          parent_id: 't1',
          parent_name: 'CVE Analysis',
          snippet: 'Details of one CVE',
          segments: [
            { text: 'Details of one ', matched: false },
            { text: 'CVE', matched: true },
          ],
          enabled: false,
        }),
        resource('skill', 'plugins', 'k1', {
          name: 'CVE triage',
          parent_id: 'p1',
          parent_name: 'cve-response',
        }),
      ],
    });
    renderAt('cve');
    const tool = await screen.findByRole('link', { name: 'get_cve' });
    expect(tool).toHaveAttribute('href', '/app/toolsets/t1/tools');
    const row = tool.closest('li') as HTMLElement;
    expect(within(row).getByText('in CVE Analysis')).toBeInTheDocument();
    expect(within(row).getByText('CVE').tagName).toBe('MARK');
    expect(within(row).getByText('Disabled')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'CVE triage' })).toHaveAttribute(
      'href',
      '/app/plugins',
    );
  });

  it('searches for an example from the empty page', async () => {
    renderAt();
    fireEvent.click(screen.getByRole('button', { name: 'Search for cve' }));
    expect(screen.getByTestId('location')).toHaveTextContent(
      '/app/search{"query":"cve"}',
    );
    expect(
      await screen.findByRole('link', { name: 'CVEs by repository' }),
    ).toBeInTheDocument();
  });

  it('says so when nothing matches', async () => {
    respond({ reports: [] });
    renderAt('zzz');
    expect(
      await screen.findByText('Nothing matches “zzz”.'),
    ).toBeInTheDocument();
  });

  it("shows the server's reason a search failed", async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({
        ok: false,
        status: 503,
        json: async () => ({
          error: 'The search took too long and was stopped.',
        }),
      }),
    );
    renderAt('the');
    expect(
      await screen.findByText('The search took too long and was stopped.'),
    ).toBeInTheDocument();
  });

  it('says search is unavailable when the server gives no reason', async () => {
    fetchMock.mockImplementation(() =>
      Promise.resolve({ ok: false, status: 503, json: async () => ({}) }),
    );
    renderAt('the');
    expect(
      await screen.findByText(
        'Search is unavailable right now. Try again shortly.',
      ),
    ).toBeInTheDocument();
  });

  it('fetches nothing for a user with nothing to search', () => {
    granted = new Set();
    renderAt('werkzeug');
    expect(
      screen.getByText('You do not have access to anything to search.'),
    ).toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });
});
