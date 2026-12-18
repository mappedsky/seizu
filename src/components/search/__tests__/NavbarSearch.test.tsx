import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { AuthContext } from 'src/auth.context';
import { AuthConfigContext } from 'src/authConfig.context';
import NavbarSearch from 'src/components/search/NavbarSearch';

const suggestions = [
  {
    kind: 'tool',
    id: 'tool1',
    name: 'get_cve',
    name_segments: [
      { text: 'get_', matched: false },
      { text: 'cve', matched: true },
    ],
    parent_id: 't1',
    parent_name: 'CVE Analysis',
  },
  {
    kind: 'report',
    id: 'r1',
    name: 'CVEs',
    name_segments: [],
    parent_id: null,
    parent_name: null,
  },
];

function Location() {
  const location = useLocation();
  return (
    <div data-testid="location">
      {location.pathname + JSON.stringify(location.state)}
    </div>
  );
}

function renderSearch() {
  return render(
    <MemoryRouter initialEntries={['/app/dashboard']}>
      <AuthConfigContext
        value={{ auth_required: true, oidc: null, loaded: true }}
      >
        <AuthContext value={{ accessToken: 'token', isLoading: false }}>
          <NavbarSearch />
          <Location />
        </AuthContext>
      </AuthConfigContext>
    </MemoryRouter>,
  );
}

describe('NavbarSearch', () => {
  const originalFetch = global.fetch;
  let fetchMock: jest.Mock;

  beforeEach(() => {
    fetchMock = jest.fn((_url: string, init?: RequestInit) =>
      Promise.resolve({
        ok: true,
        status: 200,
        json: async () => ({
          query: JSON.parse(String(init?.body)).query,
          suggestions,
        }),
      }),
    );
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  afterEach(() => {
    cleanup();
    global.fetch = originalFetch;
  });

  // By text: computing every option's accessible name inside the popper is
  // slow enough to time a role query out.
  const findOption = async (text: string) =>
    (await screen.findByText(
      (_, element) =>
        element?.getAttribute('role') === 'option' &&
        (element.textContent ?? '').startsWith(text),
    )) as HTMLElement;

  const type = (value: string) => {
    const box = screen.getByRole('combobox', { name: 'Search' });
    fireEvent.change(box, { target: { value } });
    return box;
  };

  it('suggests records by name while typing', async () => {
    renderSearch();
    type('cve');
    expect(await findOption('get_cve')).toHaveTextContent(
      'get_cvein CVE AnalysisTool',
    );
    const options = document.querySelectorAll('[role="option"]');
    expect(options[0]).toHaveTextContent('Search for “cve”');
    expect(options[1].querySelector('mark')).toHaveTextContent('cve');
    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect(url).toBe('/api/v1/search/suggest');
    expect(init.headers).toMatchObject({ 'X-Seizu-Csrf': '1' });
    expect(JSON.parse(init.body as string)).toEqual({ query: 'cve', limit: 8 });
  });

  it('goes straight to a suggested record', async () => {
    renderSearch();
    type('cve');
    fireEvent.click(await findOption('get_cve'));
    expect(screen.getByTestId('location')).toHaveTextContent(
      '/app/toolsets/t1/tools{"openId":"tool1"}',
    );
    expect(screen.getByRole('combobox', { name: 'Search' })).toHaveValue('');
  });

  it('opens the search page on Enter', async () => {
    renderSearch();
    const box = type('  cve  ');
    await findOption('get_cve');
    fireEvent.keyDown(box, { key: 'Enter' });
    expect(screen.getByTestId('location')).toHaveTextContent(
      '/app/search{"query":"cve"}',
    );
  });

  it('fetches nothing until a word has three letters or digits', async () => {
    renderSearch();
    type('cv');
    await new Promise((resolve) => setTimeout(resolve, 250));
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('aborts a request that later typing supersedes', async () => {
    const signals: AbortSignal[] = [];
    fetchMock.mockImplementation((_url: string, init?: RequestInit) => {
      signals.push(init?.signal as AbortSignal);
      // Never answers, as a slow server would not before the next keystroke.
      return new Promise(() => {});
    });
    renderSearch();
    type('cve');
    await waitFor(() => expect(signals).toHaveLength(1));
    type('cves');
    // At the keystroke, before the next request's pause.
    expect(signals[0].aborted).toBe(true);
    expect(signals).toHaveLength(1);
    await waitFor(() => expect(signals).toHaveLength(2));
    expect(signals[1].aborted).toBe(false);
  });

  it('offers nothing for older text while typing continues', async () => {
    renderSearch();
    type('cve');
    await findOption('get_cve');
    type('cvex');
    expect(document.querySelectorAll('[role="option"]')).toHaveLength(1);
    expect(document.querySelector('[role="option"]')).toHaveTextContent(
      'Search for “cvex”',
    );
  });

  it('fetches nothing for blank input', async () => {
    renderSearch();
    type('   ');
    await new Promise((resolve) => setTimeout(resolve, 250));
    expect(fetchMock).not.toHaveBeenCalled();
    expect(screen.queryByRole('option')).not.toBeInTheDocument();
  });
});
