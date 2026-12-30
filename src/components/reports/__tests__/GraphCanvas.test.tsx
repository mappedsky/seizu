import { useState } from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import GraphDetailSheet, {
  settle,
  type SheetStop,
} from '../graph/GraphDetailSheet';
import GraphCanvas, {
  type GraphView,
  INITIAL_VIEW,
} from '../graph/GraphCanvas';

const deps = Array.from({ length: 12 }, (_, i) => `dep-${i}`);
const GRAPH = {
  nodes: [
    { id: 'repo', label: 'seizu', group: 'Repo' },
    ...deps.map((id) => ({ id, label: id, group: 'Dependency' })),
  ],
  links: deps.map((id) => ({ source: 'repo', target: id, type: 'REQUIRES' })),
};

function Harness() {
  const [view, setView] = useState<GraphView>(INITIAL_VIEW);
  return (
    <GraphCanvas
      graph={GRAPH}
      nodeLabelKey="label"
      nodeColorByKey="group"
      fillHeight={false}
      view={view}
      onViewChange={(change) => setView((v) => ({ ...v, ...change }))}
    />
  );
}

const drawn = (container: HTMLElement) =>
  [...container.querySelectorAll<HTMLElement>('.react-flow__node')].map(
    (n) => n.dataset['id'],
  );

describe('GraphDetailSheet', () => {
  function Sheet({ onClose = () => {} }: { onClose?: () => void }) {
    const [stop, setStop] = useState<SheetStop>('peek');
    return (
      <GraphDetailSheet
        title="repo"
        summary="Repo · 2 connections"
        stop={stop}
        onStop={setStop}
        onClose={onClose}
      >
        <button type="button">inside</button>
      </GraphDetailSheet>
    );
  }

  it('opens and closes from its header', () => {
    render(<Sheet />);
    const inside = screen.getByText('inside').parentElement!;
    expect(inside.hasAttribute('inert')).toBe(true);
    fireEvent.click(screen.getByLabelText('Show details'));
    expect(inside.hasAttribute('inert')).toBe(false);
    fireEvent.click(screen.getByLabelText('Hide details'));
    expect(inside.hasAttribute('inert')).toBe(true);
  });

  it('settles at the nearest stop, and goes when swiped down', () => {
    expect(settle(80, 500)).toBe('peek');
    expect(settle(240, 500)).toBe('half');
    expect(settle(460, 500)).toBe('full');
    expect(settle(20, 500)).toBeNull();
  });
});

describe('GraphCanvas', () => {
  it('folds alike nodes, opens them on request, and folds them again', () => {
    const { container } = render(<Harness />);
    expect(drawn(container)).toEqual(['repo', 'stack:dep-0']);
    // The key still counts every node.
    expect(screen.getByText('13 nodes')).toBeTruthy();

    fireEvent.click(screen.getByText('12 nodes'));
    expect(drawn(container)).toHaveLength(13);

    fireEvent.click(screen.getByRole('button', { name: 'Fold stacks' }));
    expect(drawn(container)).toHaveLength(2);
  });

  it('finds a node inside a stack and walks its connections', () => {
    const { container } = render(<Harness />);
    const field = screen.getByLabelText('Find a node');
    fireEvent.change(field, { target: { value: 'dep-7' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(drawn(container)).toHaveLength(13);

    const details = screen.getByRole('complementary', { name: 'Details' });
    expect(within(details).getByRole('heading', { level: 4 }).textContent).toBe(
      'dep-7',
    );
    fireEvent.click(within(details).getByRole('button', { name: 'seizu' }));
    expect(within(details).getByRole('heading', { level: 4 }).textContent).toBe(
      'seizu',
    );

    fireEvent.click(screen.getByRole('button', { name: 'Close details' }));
    expect(screen.queryByRole('complementary')).toBeNull();
  });

  it('opens the search from its button, and Escape puts it away', () => {
    render(<Harness />);
    const button = screen.getByLabelText('Search nodes');
    fireEvent.click(button);
    const field = screen.getByLabelText<HTMLInputElement>('Find a node');
    expect(document.activeElement).toBe(field);
    fireEvent.change(field, { target: { value: 'dep-7' } });
    fireEvent.keyDown(field, { key: 'Escape' });
    expect(field.value).toBe('');
    expect(document.activeElement).toBe(button);
  });

  it('opens the key from its button, and closes it on a choice', () => {
    render(<Harness />);
    const button = screen.getByLabelText('Filter by type');
    fireEvent.click(button);
    expect(button.getAttribute('aria-expanded')).toBe('true');
    const key = screen.getByLabelText('Node groups');
    fireEvent.click(within(key).getByText('Repo'));
    expect(button.getAttribute('aria-expanded')).toBe('false');
    fireEvent.click(screen.getByLabelText('Clear filter Repo'));
    expect(screen.queryByLabelText('Clear filter Repo')).toBeNull();

    fireEvent.click(button);
    fireEvent.keyDown(button, { key: 'Escape' });
    expect(button.getAttribute('aria-expanded')).toBe('false');
  });

  it('opens a node from the keyboard, and Escape closes it', () => {
    const { container } = render(<Harness />);
    const node = container.querySelector('[data-id="repo"]')!;
    fireEvent.keyDown(node, { key: 'Enter' });
    expect(screen.getByRole('complementary', { name: 'Details' })).toBeTruthy();
    // From inside the details as well as from the chart.
    fireEvent.keyDown(screen.getByRole('button', { name: 'Close details' }), {
      key: 'Escape',
    });
    expect(screen.queryByRole('complementary')).toBeNull();
    fireEvent.keyDown(node, { key: 'Enter' });
    fireEvent.keyDown(node, { key: 'Escape' });
    expect(screen.queryByRole('complementary')).toBeNull();
  });

  it('folds and expands the relationships of the selected node', () => {
    const { container } = render(<Harness />);
    fireEvent.click(screen.getByText('seizu'));
    // Folded already, since the dependencies are alike.
    fireEvent.click(
      screen.getByRole('button', { name: 'Expand REQUIRES to 12 nodes' }),
    );
    expect(drawn(container)).toHaveLength(13);
    fireEvent.click(
      screen.getByRole('button', { name: 'Fold REQUIRES to 12 nodes' }),
    );
    expect(drawn(container)).toHaveLength(2);
    expect(screen.getByRole('complementary', { name: 'Details' })).toBeTruthy();
  });

  it('names the type on every card, a stack included', () => {
    const { container } = render(<Harness />);
    const text = (id: string) =>
      container.querySelector(`[data-id="${id}"]`)!.textContent;
    expect(text('repo')).toBe('seizuRepo');
    expect(text('stack:dep-0')).toBe('12 nodesDependency');
  });

  it('switches layout', () => {
    const { container } = render(<Harness />);
    expect(container.querySelector('.react-flow__node-card')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Stars' }));
    expect(container.querySelector('.react-flow__node-star')).toBeTruthy();
  });
});
