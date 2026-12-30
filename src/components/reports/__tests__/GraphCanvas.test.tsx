import { useState } from 'react';
import { act, fireEvent, render, screen, within } from '@testing-library/react';
import GraphDetailSheet, {
  settle,
  type SheetStop,
} from '../graph/GraphDetailSheet';
import {
  arrange,
  type Arrangement,
  type ArrangeRequest,
} from '../graph/graphArrange';
import type { GraphData } from '../graph/graphData';
import { foldGraph } from '../graph/graphLayout';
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

function Harness({
  graph = GRAPH,
  initial = INITIAL_VIEW,
  away = false,
}: {
  graph?: GraphData;
  initial?: GraphView;
  /** Another tab is shown, while the panel keeps the view. */
  away?: boolean;
}) {
  const [view, setView] = useState<GraphView>(initial);
  if (away) return null;
  return (
    <GraphCanvas
      graph={graph}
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

describe('selecting a relationship across a refresh', () => {
  const parallel = (ids: Array<number | undefined>): GraphData => ({
    nodes: [
      { id: 'a', group: 'A' },
      { id: 'b', group: 'B' },
    ],
    links: ids.map((id, i) => ({
      source: 'a',
      target: 'b',
      type: 'USES',
      ...(id !== undefined && { id }),
      properties: { note: `note-${id ?? i}` },
    })),
  });
  /** A canvas with the graph's first relationship selected. */
  const selectFirst = (graph: GraphData) => {
    const { links } = foldGraph(graph.nodes, graph.links, (n) =>
      String(n.group),
    );
    return (
      <Harness
        graph={graph}
        initial={{
          ...INITIAL_VIEW,
          selected: { kind: 'link', id: links[0].id },
        }}
      />
    );
  };

  it('keeps one with an id, whatever the order', () => {
    const { rerender } = render(selectFirst(parallel([1, 2])));
    expect(screen.getByText('note-1')).toBeTruthy();
    rerender(<Harness graph={parallel([2, 1])} />);
    expect(screen.getByText('note-1')).toBeTruthy();
  });

  it('lets go of one without, rather than show another', () => {
    const { rerender } = render(selectFirst(parallel([undefined, undefined])));
    expect(screen.getByText('note-0')).toBeTruthy();
    rerender(<Harness graph={parallel([undefined, undefined])} />);
    expect(screen.queryByRole('complementary')).toBeNull();
  });
});

/** A repository with dependencies that all fold into one stack. */
const hub = (count: number): GraphData => ({
  nodes: [
    { id: 'repo', group: 'Repo' },
    ...Array.from({ length: count }, (_, i) => ({
      id: `dep-${i}`,
      group: 'Dependency',
    })),
  ],
  links: Array.from({ length: count }, (_, i) => ({
    source: 'repo',
    target: `dep-${i}`,
    type: 'REQUIRES',
  })),
});

describe('a large graph', () => {
  const chain = (count: number): GraphData => {
    const ids = Array.from({ length: count }, (_, i) => `n${i}`);
    return {
      nodes: ids.map((id) => ({ id, group: 'G' })),
      links: ids
        .slice(1)
        .map((target, i) => ({ source: ids[i], target, type: 'NEXT' })),
    };
  };

  class FakeWorker {
    static made: FakeWorker[] = [];
    onmessage: ((event: { data: Arrangement }) => void) | null = null;
    onerror: (() => void) | null = null;
    request: ArrangeRequest | null = null;
    stopped = false;
    constructor() {
      FakeWorker.made.push(this);
    }
    postMessage(request: ArrangeRequest) {
      this.request = structuredClone(request);
    }
    terminate() {
      this.stopped = true;
    }
    answer() {
      const data = arrange(this.request!);
      act(() => this.onmessage?.({ data }));
    }
  }
  const RealWorker = globalThis.Worker;
  beforeEach(() => {
    FakeWorker.made = [];
    globalThis.Worker = FakeWorker as unknown as typeof Worker;
  });
  afterEach(() => {
    globalThis.Worker = RealWorker;
  });

  it('is laid out in a worker, and shown when that is done', () => {
    const { container } = render(<Harness graph={chain(50)} />);
    expect(screen.getByText('Laying out 50 nodes…')).toBeTruthy();
    expect(drawn(container)).toEqual([]);
    FakeWorker.made[0].answer();
    expect(drawn(container)).toHaveLength(50);
    expect(screen.queryByText('Laying out 50 nodes…')).toBeNull();
    expect(FakeWorker.made[0].stopped).toBe(true);
  });

  it('stops a layout that is no longer wanted', () => {
    const { container, rerender, unmount } = render(
      <Harness graph={chain(50)} />,
    );
    rerender(<Harness graph={chain(60)} />);
    expect(FakeWorker.made.map((w) => w.stopped)).toEqual([true, false]);
    FakeWorker.made[1].answer();
    expect(drawn(container)).toHaveLength(60);

    // The chart stays while another layout of it is worked out.
    fireEvent.click(screen.getByRole('button', { name: 'Layers' }));
    expect(drawn(container)).toHaveLength(60);
    expect(FakeWorker.made).toHaveLength(3);
    unmount();
    expect(FakeWorker.made[2].stopped).toBe(true);
  });

  it('says so when it could not be laid out', () => {
    render(<Harness graph={chain(50)} />);
    act(() => FakeWorker.made[0].onerror?.());
    expect(screen.getByText(/could not be laid out/)).toBeTruthy();
  });

  it('opens the stack of a match found before the first layout is ready', () => {
    const line = chain(50);
    const deps = hub(12);
    const { container } = render(
      <Harness
        graph={{
          nodes: [...line.nodes, ...deps.nodes],
          links: [...line.links, ...deps.links],
        }}
      />,
    );
    const field = screen.getByLabelText('Find a node');
    fireEvent.change(field, { target: { value: 'dep-7' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(screen.getByRole('complementary', { name: 'Details' })).toBeTruthy();
    const { made } = FakeWorker;
    expect(made.map((w) => w.stopped)).toEqual([true, false]);
    made[1].answer();
    expect(drawn(container)).toContain('dep-7');
  });

  it('takes only the match out of a stack too large to open', () => {
    const { container } = render(<Harness graph={hub(800)} />);
    const field = screen.getByLabelText('Find a node');
    fireEvent.change(field, { target: { value: 'dep-799' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(drawn(container)).toHaveLength(3);
    expect(drawn(container)).toContain('dep-799');
  });

  it('takes only the match out of a fold the reader made', () => {
    // A relationship of its own to itself keeps each from folding unasked.
    const deps = hub(400);
    const graph = {
      nodes: deps.nodes,
      links: [
        ...deps.links,
        ...deps.nodes.slice(1).map(({ id }) => ({
          source: id,
          target: id,
          type: 'SELF',
        })),
      ],
    };
    const fold = { node: 'repo', type: 'REQUIRES', outgoing: true };
    const { container } = render(
      <Harness
        graph={graph}
        initial={{
          ...INITIAL_VIEW,
          folding: { ...INITIAL_VIEW.folding, folds: [fold] },
        }}
      />,
    );
    const field = screen.getByLabelText('Find a node');
    fireEvent.change(field, { target: { value: 'dep-399' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(drawn(container)).toHaveLength(3);
    expect(drawn(container)).toContain('dep-399');
    fireEvent.click(screen.getByRole('button', { name: 'Fold stacks' }));
    expect(drawn(container)).toHaveLength(2);
  });

  it('shows the stack of a match there is no room to take out', () => {
    const line = chain(498);
    const deps = hub(12);
    const { container } = render(
      <Harness
        graph={{
          nodes: [...line.nodes, ...deps.nodes],
          links: [...line.links, ...deps.links],
        }}
      />,
    );
    FakeWorker.made[0].answer();
    const before = drawn(container);
    const field = screen.getByLabelText('Find a node');
    fireEvent.change(field, { target: { value: 'dep-7' } });
    fireEvent.keyDown(field, { key: 'Enter' });
    expect(screen.queryByText(/too many to draw/)).toBeNull();
    expect(drawn(container)).toEqual(before);
    const details = screen.getByRole('complementary', { name: 'Details' });
    expect(within(details).getByRole('heading', { level: 4 }).textContent).toBe(
      'dep-7',
    );
  });

  it('counts nodes and relationships against one budget', () => {
    const { unmount } = render(<Harness graph={chain(500)} />);
    expect(FakeWorker.made).toHaveLength(1);
    unmount();
    render(<Harness graph={chain(510)} />);
    expect(FakeWorker.made).toHaveLength(1);
    expect(screen.getByText(/too many to draw/)).toBeTruthy();
  });

  it('is drawn past the budget when asked for', () => {
    const { container } = render(<Harness graph={chain(600)} />);
    expect(FakeWorker.made).toEqual([]);
    fireEvent.click(screen.getByRole('button', { name: 'Draw anyway' }));
    FakeWorker.made[0].answer();
    expect(drawn(container)).toHaveLength(600);
  });

  it('asks again for new results, but not on return to the same ones', () => {
    const graph = chain(600);
    const { rerender } = render(<Harness graph={graph} />);
    fireEvent.click(screen.getByRole('button', { name: 'Draw anyway' }));
    rerender(<Harness graph={graph} away />);
    rerender(<Harness graph={graph} />);
    expect(screen.queryByText(/too many to draw/)).toBeNull();

    const before = FakeWorker.made.length;
    rerender(<Harness graph={chain(1400)} />);
    expect(screen.getByRole('button', { name: 'Draw anyway' })).toBeTruthy();
    expect(FakeWorker.made).toHaveLength(before);
    expect(FakeWorker.made.every((w) => w.stopped)).toBe(true);
  });

  it('is not folded when that would take too long', () => {
    // Folded, this would be two cards.
    render(<Harness graph={hub(12_000)} />);
    expect(screen.getByRole('status').textContent).toContain(
      '12,001 nodes and 12,000 relationships are too many to draw',
    );
    expect(screen.queryByRole('button', { name: 'Fold stacks' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Draw anyway' })).toBeNull();
  });

  it('is not drawn past what the page can show', () => {
    const { container } = render(<Harness graph={chain(1600)} />);
    expect(FakeWorker.made).toEqual([]);
    expect(container.querySelector('.react-flow')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain(
      '1,600 nodes and 1,599 relationships are too many to draw',
    );
    expect(screen.queryByRole('button', { name: 'Draw anyway' })).toBeNull();
  });
});
