import dagre from '@dagrejs/dagre';
import type { GraphLink, GraphNode } from '../graph/graphData';
import { BRANCH_MAX, branchRoutes } from '../graph/graphBranches';
import {
  branchEdge,
  carried,
  layerEdge,
  parallelBend,
  starEdge,
} from '../graph/graphEdgePath';
import {
  cardSize,
  foldGraph,
  layCards,
  layCardsDown,
  layeredLayout,
  mayLayer,
  NO_FOLDING,
  preferredLayout,
  STACK_MIN,
  starLayout,
  type Folding,
  withFold,
  withOpened,
} from '../graph/graphLayout';

const NONE = NO_FOLDING;
const groupOf = (n: GraphNode) => String(n.group);

/** One repository requiring `count` dependencies, the first of them shared. */
function fan(count: number): { nodes: GraphNode[]; links: GraphLink[] } {
  const deps = Array.from({ length: count }, (_, i) => `dep-${i}`);
  return {
    nodes: [
      { id: 'repo', group: 'Repo' },
      { id: 'other', group: 'Repo' },
      ...deps.map((id) => ({ id, group: 'Dependency' })),
    ],
    links: [
      ...deps.map((id) => ({ source: 'repo', target: id, type: 'REQUIRES' })),
      { source: 'other', target: 'dep-0', type: 'REQUIRES' },
    ],
  };
}

describe('foldGraph', () => {
  it('folds interchangeable nodes and bundles their relationships', () => {
    const { nodes, links } = fan(STACK_MIN + 1);
    const folded = foldGraph(nodes, links, groupOf);
    expect(folded.stacks.map((s) => s.members.length)).toEqual([STACK_MIN]);
    // The dependency with a second dependant is not like the rest.
    expect(folded.nodes.map((n) => n.id)).toEqual(['repo', 'other', 'dep-0']);
    const bundle = folded.links.find((l) => l.count > 1);
    expect(bundle).toMatchObject({
      source: 'repo',
      target: folded.stacks[0].id,
      count: STACK_MIN,
    });
    expect(folded.links.reduce((sum, l) => sum + l.count, 0)).toBe(
      links.length,
    );
  });

  it('draws the nodes of an open stack', () => {
    const { nodes, links } = fan(20);
    const refold = (f: Folding) => foldGraph(nodes, links, groupOf, f);
    const folding = withOpened(NONE, new Set(['dep-3']), refold);
    const open = refold(folding);
    expect(open.stacks).toEqual([]);
    expect(open.nodes).toHaveLength(nodes.length);
  });

  it('leaves a few alike, and nodes with no relationships, unfolded', () => {
    const { nodes, links } = fan(STACK_MIN);
    expect(foldGraph(nodes, links, groupOf).stacks).toEqual([]);
    expect(foldGraph(nodes, [], groupOf).stacks).toEqual([]);
  });

  describe('naming relationships', () => {
    const { nodes } = fan(2);
    // As a refresh gives them: new objects each time.
    const result = (ids: Array<number | undefined>) =>
      ids.map((id, i) => ({
        source: 'repo',
        target: 'dep-0',
        type: 'B',
        ...(id !== undefined && { id }),
        properties: { nth: i },
      }));
    const named = (links: GraphLink[]) =>
      foldGraph(nodes, links, groupOf).links.map((l) => l.id);

    it('keeps the name of one with its own id, whatever the order', () => {
      const before = named(result([1, 2]));
      expect(new Set(before).size).toBe(2);
      expect(named(result([2, 1]))).toEqual([...before].reverse());
    });

    it('never gives a name to another when they have no ids', () => {
      const links = result([undefined, undefined]);
      const before = named(links);
      expect(new Set(before).size).toBe(2);
      // Folding the same results again changes nothing.
      expect(named(links)).toEqual(before);
      for (const id of named(result([undefined, undefined]))) {
        expect(before).not.toContain(id);
      }
    });

    it('does not trust an id that two share', () => {
      const before = named(result([1, 1]));
      expect(new Set(before).size).toBe(2);
      for (const id of named(result([1]))) expect(before).not.toContain(id);
    });
  });

  it('drops links to nodes the graph does not hold', () => {
    const folded = foldGraph(
      [{ id: 'a' }],
      [{ source: 'a', target: 'missing' }],
      groupOf,
    );
    expect(folded.links).toEqual([]);
  });
});

describe("folding one node's relationships", () => {
  // A repository with three workflows and an owner; the workflows differ in
  // what they use, so they never fold by themselves.
  const nodes: GraphNode[] = [
    { id: 'repo', group: 'Repo' },
    { id: 'org', group: 'Org' },
    ...['ci', 'publish', 'lint'].map((id) => ({ id, group: 'Workflow' })),
    { id: 'checkout', group: 'Action' },
  ];
  const links: GraphLink[] = [
    { source: 'org', target: 'repo', type: 'HAS' },
    ...['ci', 'publish', 'lint'].map((target) => ({
      source: 'repo',
      target,
      type: 'HAS',
    })),
    { source: 'ci', target: 'checkout', type: 'USES' },
    { source: 'publish', target: 'checkout', type: 'USES' },
  ];
  const refold = (f: Folding) => foldGraph(nodes, links, groupOf, f);
  const fold = { node: 'repo', type: 'HAS', outgoing: true };
  const workflows = new Set(['ci', 'publish', 'lint']);

  it('stacks the far end, keeping what lies beyond joined to it', () => {
    const { stacks, links: drawn } = refold(withFold(NONE, fold, workflows));
    expect(stacks.map((s) => s.members.length)).toEqual([3]);
    expect(drawn.map((l) => [l.source, l.target, l.count]).sort()).toEqual(
      [
        ['org', 'repo', 1],
        ['repo', stacks[0].id, 3],
        [stacks[0].id, 'checkout', 2],
      ].sort(),
    );
  });

  it('opens again, leaving no trace', () => {
    const folded = withFold(NONE, fold, workflows);
    expect(withOpened(folded, new Set(['ci']), refold)).toEqual(NONE);
  });

  it('keeps nodes let out of a fold from folding by themselves', () => {
    const many = fan(20);
    const again = (f: Folding) => foldGraph(many.nodes, many.links, groupOf, f);
    const relation = { node: 'repo', type: 'REQUIRES', outgoing: true };
    const deps = new Set(many.nodes.slice(2).map((n) => String(n.id)));
    const folded = withFold(NONE, relation, deps);
    expect(again(folded).stacks[0].members).toHaveLength(20);
    const opened = withOpened(folded, new Set(['dep-5']), again);
    expect(again(opened).stacks).toEqual([]);
    // Folding again takes them back in.
    expect(withFold(opened, relation, deps).open).toEqual([]);
  });
});

describe('folding for a phone', () => {
  // Every workflow uses its own pair of actions, so no two nodes are alike.
  const ids = (kind: string, n: number) =>
    Array.from({ length: n }, (_, i) => `${kind}-${i}`);
  const nodes: GraphNode[] = [
    { id: 'repo', group: 'Repo' },
    ...ids('flow', 6).map((id) => ({ id, group: 'Workflow' })),
    ...ids('action', 7).map((id) => ({ id, group: 'Action' })),
  ];
  const links: GraphLink[] = ids('flow', 6).flatMap((id, i) => [
    { source: 'repo', target: id, type: 'HAS' },
    { source: id, target: `action-${i}`, type: 'USES' },
    { source: id, target: `action-${i + 1}`, type: 'USES' },
  ]);
  const refold = (f: Folding) => foldGraph(nodes, links, groupOf, f, true);

  it('folds nodes of one kind, largest set first, until they fit', () => {
    expect(foldGraph(nodes, links, groupOf).stacks).toEqual([]);
    const { stacks, nodes: left } = refold(NONE);
    expect(stacks.map((s) => [s.group, s.members.length, s.loose])).toEqual([
      ['Action', 7, true],
    ]);
    expect(left).toHaveLength(7);
  });

  it('takes one node out of its stack and leaves the rest', () => {
    const opened = withOpened(NONE, new Set(['action-3']), refold, true);
    const { stacks, nodes: left } = refold(opened);
    expect(stacks[0].members).toHaveLength(6);
    expect(left.map((n) => n.id)).toContain('action-3');
  });

  it('splits a loose stack without touching another', () => {
    const split = nodes
      .filter((n) => n.group === 'Action')
      .map((n) => String(n.id));
    expect(refold({ ...NONE, split }).stacks).toEqual([]);
  });

  it('lays the layers down the page, two cards across', () => {
    const { nodes: left, stacks, links: drawn } = refold(NONE);
    const cards = [
      ...left.map((n) => ({
        id: String(n.id),
        name: String(n.id),
        group: String(n.group),
      })),
      { id: stacks[0].id, name: '7 nodes', group: 'Action', members: 7 },
    ];
    const { centres, down, width } = layCardsDown(cards, drawn);
    const y = (id: string) => centres.get(id)!.y;
    expect(y('repo')).toBeLessThan(y('flow-0'));
    expect(y('flow-5')).toBeLessThan(y(stacks[0].id));
    expect(new Set(ids('flow', 6).map(y)).size).toBe(3);
    expect(width).toBeLessThan(400);
    // The twelve that meet at the stack are named once, by their total.
    expect([...down.values()].flatMap((d) => d.label ?? []).sort()).toEqual([
      'HAS',
      'HAS',
      'USES ×12',
    ]);
  });
});

describe('branchRoutes', () => {
  const spokes = (count: number) => {
    const ids = Array.from({ length: count }, (_, i) => `leaf-${i}`);
    const centres = new Map([['hub', { x: 0, y: 0 }]]);
    ids.forEach((id, i) => {
      const angle = i * 2.4;
      const r = 90 + 6 * i;
      centres.set(id, { x: r * Math.cos(angle), y: r * Math.sin(angle) });
    });
    const links = ids.map((id) => ({ id, source: 'hub', target: id }));
    const diameters = new Map([...centres.keys()].map((id) => [id, 12]));
    return { ids, centres, links, diameters };
  };

  it('gathers the lines of a hub into a few trunks', () => {
    const { centres, links, diameters } = spokes(80);
    const routes = branchRoutes(centres, diameters, links);
    const trunks = new Set(
      links.map(({ id }) => JSON.stringify(routes.get(id)?.[0] ?? id)),
    );
    expect(trunks.size).toBeLessThan(25);
    routes.forEach((via) =>
      via.forEach((p) => expect(Number.isFinite(p.x + p.y)).toBe(true)),
    );
  });

  it('runs from source to target whichever end is the hub', () => {
    const { centres, links, diameters } = spokes(30);
    const out = branchRoutes(centres, diameters, links);
    const back = branchRoutes(
      centres,
      diameters,
      links.map(({ id, source, target }) => ({
        id,
        source: target,
        target: source,
      })),
    );
    out.forEach((via, id) => expect(back.get(id)).toEqual([...via].reverse()));
  });

  it('leaves small fans straight, and stars in one place finite', () => {
    const { centres, links, diameters } = spokes(6);
    expect(branchRoutes(centres, diameters, links).size).toBe(0);
    const heap = spokes(20);
    heap.ids.forEach((id) => heap.centres.set(id, { x: 0, y: 0 }));
    branchRoutes(heap.centres, heap.diameters, heap.links).forEach((via) =>
      via.forEach((p) => expect(Number.isFinite(p.x + p.y)).toBe(true)),
    );
  });

  it('leaves a hub with too many straight, and the others gathered', () => {
    const { centres, links, diameters } = spokes(BRANCH_MAX + 1);
    const small = spokes(30);
    small.centres.forEach((at, id) => {
      centres.set(`other-${id}`, { x: at.x + 9000, y: at.y });
      diameters.set(`other-${id}`, 12);
    });
    const others = small.links.map(({ id, target }) => ({
      id: `other-${id}`,
      source: 'other-hub',
      target: `other-${target}`,
    }));
    const routes = branchRoutes(centres, diameters, [...links, ...others]);
    expect(routes.size).toBeGreaterThan(0);
    expect([...routes.keys()].filter((id) => !id.startsWith('other-'))).toEqual(
      [],
    );
  });

  it('ignores points that would turn the arrow back on itself', () => {
    const from = { x: 0, y: 0 };
    const to = { x: 200, y: 0 };
    const beyond = [
      { x: 100, y: 30 },
      { x: 205, y: 4 },
    ];
    const { tip } = branchEdge(from, to, 10, 9, beyond, 8);
    expect(tip.x).toBeLessThan(to.x);
    expect(Math.abs(tip.angle)).toBeLessThan(45);
    expect(branchEdge(from, to, 10, 9, [to], 8).path).toBe(
      starEdge(from, to, 10, 9, 0, 8).path,
    );
  });

  it('carries a route along when its ends move', () => {
    const route = {
      from: { x: 0, y: 0 },
      to: { x: 10, y: 0 },
      via: [{ x: 5, y: 5 }],
    };
    const [p] = carried(route, { x: 0, y: 0 }, { x: 0, y: 20 });
    expect(p.x).toBeCloseTo(-10);
    expect(p.y).toBeCloseTo(10);
  });
});

describe('layeredLayout', () => {
  it('lays out a tangle without dagre, every node in a layer', () => {
    const ids = Array.from({ length: 120 }, (_, i) => `n${i}`);
    const links = [1, 7, 31, 3, 11].flatMap((step) =>
      ids.map((source, i) => ({
        id: `${source}-${step}`,
        source,
        target: ids[(i + step) % ids.length],
        count: 1,
      })),
    );
    const sizes = new Map(ids.map((id) => [id, { width: 100, height: 40 }]));
    const dagreLayout = jest.spyOn(dagre, 'layout');
    const { centres, layers, width } = layeredLayout(sizes, links, false);
    expect(dagreLayout).not.toHaveBeenCalled();
    dagreLayout.mockRestore();
    // Each step of 31 crosses a quarter, so nothing is far from the start.
    expect(layers).toBeGreaterThan(1);
    expect(layers).toBeLessThan(15);
    expect(Number.isFinite(width)).toBe(true);
    const places = [...centres.values()].map((c) => `${c.x},${c.y}`);
    expect(new Set(places).size).toBe(ids.length);
  });

  const link = (source: string, target: string) => ({
    id: `${source}-${target}`,
    source,
    target,
    count: 1,
  });
  const sizes = new Map(
    ['org', 'repo', 'flow'].map((id) => [id, cardSize(id, 'Group')]),
  );

  it('sets nodes out left to right along their relationships', () => {
    const { centres, layers, rows } = layeredLayout(
      sizes,
      [link('org', 'repo'), link('repo', 'flow')],
      false,
    );
    expect(centres.get('org')!.x).toBeLessThan(centres.get('repo')!.x);
    expect(centres.get('repo')!.x).toBeLessThan(centres.get('flow')!.x);
    expect({ layers, rows }).toEqual({ layers: 3, rows: 1 });
  });

  it('routes a relationship that passes a layer around it', () => {
    const { routes } = layeredLayout(
      sizes,
      [link('org', 'repo'), link('repo', 'flow'), link('org', 'flow')],
      false,
    );
    expect([...routes.keys()]).toEqual(['org-flow']);
  });

  it('survives cycles and self-relationships', () => {
    const { centres } = layeredLayout(
      sizes,
      [link('org', 'repo'), link('repo', 'org'), link('flow', 'flow')],
      true,
    );
    expect(centres.size).toBe(3);
  });
});

describe('layCards', () => {
  it('gives the cards of a layer one width, and every card one height', () => {
    const cards = [
      { id: 'repo', name: 'repo', group: 'Repo' },
      { id: 'short', name: 'ms', group: 'Dep' },
      { id: 'long', name: 'a-much-longer-package-name', group: 'Dep' },
    ];
    const links = ['short', 'long'].map((target) => ({
      id: target,
      source: 'repo',
      target,
      count: 1,
    }));
    const { sizes } = layCards(cards, links, false);
    expect(sizes.get('short')!.width).toBe(sizes.get('long')!.width);
    expect(sizes.get('repo')!.width).toBeLessThan(sizes.get('long')!.width);
    expect(new Set([...sizes.values()].map((s) => s.height)).size).toBe(1);
  });
});

describe('choosing a layout', () => {
  it('opens in layers only when its cards would be readable', () => {
    const fits = { height: 500, layers: 3, width: 900 };
    expect(preferredLayout(fits, 640)).toBe('layers');
    expect(preferredLayout({ ...fits, height: 700 }, 640)).toBe('stars');
    expect(preferredLayout({ ...fits, layers: 1 }, 640)).toBe('stars');
    expect(preferredLayout({ ...fits, width: 4000 }, 640)).toBe('stars');
    expect(mayLayer(500, 900)).toBe(false);
    expect(mayLayer(60, 840)).toBe(false);
    expect(mayLayer(5, 0)).toBe(false);
  });
});

describe('starLayout', () => {
  it('settles the same graph the same way, with no star on another', () => {
    const ids = Array.from({ length: 40 }, (_, i) => String(i));
    const diameters = new Map(ids.map((id) => [id, 20]));
    const links = ids.slice(1).map((id) => ({ source: '0', target: id }));
    const first = starLayout(diameters, links);
    expect([...starLayout(diameters, links)]).toEqual([...first]);
    const points = [...first.values()];
    points.forEach((a, i) =>
      points
        .slice(i + 1)
        .forEach((b) =>
          expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(20),
        ),
    );
  });
});

describe('layerEdge', () => {
  it('points the way it runs, back up the layers or down them', () => {
    const left = { x: 0, y: 0 };
    const right = { x: 100, y: 40 };
    expect(layerEdge(left, right, [], 8).tip).toEqual({ ...right, angle: 0 });
    expect(layerEdge(right, left, [], 8).tip).toEqual({ ...left, angle: 180 });
  });
});

describe('starEdge', () => {
  it('runs from rim to rim and stops the arrow at the star', () => {
    const edge = starEdge({ x: 0, y: 0 }, { x: 100, y: 0 }, 10, 20, 0, 8);
    expect(edge.tip.x).toBe(78);
    expect(edge.tip.angle).toBe(0);
    expect(edge.labelAt(0.5)).toEqual({ x: 50, y: 0 });
  });

  it('bows relationships between the same pair apart', () => {
    const [a, b] = [0, 1].map((i) => parallelBend(i, 2));
    expect(a).toBe(-b);
    const mid = (bend: number) =>
      starEdge({ x: 0, y: 0 }, { x: 100, y: 0 }, 5, 5, bend, 8).labelAt(0.5).y;
    expect(mid(a)).toBeCloseTo(a);
    expect(mid(b)).toBeCloseTo(b);
  });
});
