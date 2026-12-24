import {
  matchRoutes,
  MemoryRouter,
  Route,
  Routes,
  useLocation,
} from 'react-router-dom';
import { render, screen } from '@testing-library/react';
import routes from 'src/routes';

function Location() {
  return <div data-testid="location">{useLocation().pathname}</div>;
}

/** Where the matched route's own element sends `path`. */
function follow(path: string): string | null {
  const match = matchRoutes(routes, path)?.at(-1);
  render(
    <MemoryRouter initialEntries={[path]}>
      <Routes>
        <Route path="/app/plugins/*" element={<Location />} />
        <Route
          path={`/app/${match?.route.path}`}
          element={match?.route.element}
        />
      </Routes>
    </MemoryRouter>,
  );
  return screen.getByTestId('location').textContent;
}

describe('links saved from releases that had skillsets', () => {
  it.each([
    ['/app/skillsets', '/app/plugins'],
    ['/app/skillsets/triage/skills', '/app/plugins/triage/edit'],
    ['/app/skillsets/triage/history', '/app/plugins/triage/history'],
    [
      '/app/skillsets/triage/skills/review/history',
      '/app/plugins/triage/history',
    ],
  ])('%s opens %s', (from, to) => {
    expect(follow(from)).toBe(to);
  });
});
