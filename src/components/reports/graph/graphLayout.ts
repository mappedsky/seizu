import dagre from '@dagrejs/dagre';
import {
  forceCollide,
  forceLink,
  forceManyBody,
  forceSimulation,
  forceX,
  forceY,
  type SimulationNodeDatum,
} from 'd3-force';
import { type GraphLink, type GraphNode, linkEnds } from './graphData';

/**
 * How a graph is drawn: `layers` sets it out left to right along the direction
 * of its relationships; `stars` lets it settle by how it is connected.
 */
export type GraphLayout = 'layers' | 'stars';

export interface Point {
  x: number;
  y: number;
}

export interface Size {
  width: number;
  height: number;
}

// ─── Folding ─────────────────────────────────────────────────────────────────

/** Fewest interchangeable nodes worth drawing as one stack. */
export const STACK_MIN = 8;
/** The same on a phone, where a few cards fill the panel. */
const COMPACT_STACK_MIN = 3;
/** Cards a phone can show at a readable size. */
const COMPACT_CARDS = 10;

/** Many nodes drawn as one: same group, same relationships to the same nodes. */
export interface GraphStack {
  id: string;
  group: string;
  members: GraphNode[];
  /** The fold that asked for it, when it is not one the graph made itself. */
  fold?: RelationFold;
  /** Its members differ in which nodes they are related to. */
  loose?: boolean;
}

/** One node's relationships of a type and direction, folded by the reader. */
export interface RelationFold {
  node: string;
  type: string;
  outgoing: boolean;
  /** Neighbours taken out of it since. */
  except?: string[];
}

/** What the reader has changed about how a graph folds. */
export interface Folding {
  /** Nodes kept out of the stacks the graph makes itself. */
  open: string[];
  /** Nodes kept out of the loose stacks, which may still fold with their like. */
  split: string[];
  folds: RelationFold[];
}

/** A relationship as drawn: one of the graph's own, or a stack's bundle. */
export interface DrawnLink {
  id: string;
  source: string;
  target: string;
  type?: string;
  /** How many relationships it stands for. */
  count: number;
  /** The graph's own relationship, when it stands for exactly one. */
  original?: GraphLink;
}

/** A graph with nothing opened or folded by the reader. */
export const NO_FOLDING: Folding = { open: [], split: [], folds: [] };

export interface FoldedGraph {
  nodes: GraphNode[];
  stacks: GraphStack[];
  links: DrawnLink[];
  /** The stack each folded node is in. */
  stackOf: Map<string, string>;
}

const foldKey = ({ node, type, outgoing }: RelationFold) =>
  JSON.stringify([node, type, outgoing]);
const sameFold = (a: RelationFold, b: RelationFold) =>
  foldKey(a) === foldKey(b);

/** The nodes at the far end of what a fold covers, other than its own. */
export function foldedNeighbours(
  fold: RelationFold,
  links: Array<{ source: string; target: string; type?: string }>,
): Set<string> {
  const ids = new Set<string>();
  for (const l of links) {
    if ((l.type ?? '') !== fold.type) continue;
    const [near, far] = fold.outgoing
      ? [l.source, l.target]
      : [l.target, l.source];
    if (near === fold.node && far !== fold.node) ids.add(far);
  }
  return ids;
}

/** `items` by key, without those that have none. */
export function groupBy<T>(
  items: T[],
  keyOf: (item: T) => string | undefined,
): Map<string, T[]> {
  const groups = new Map<string, T[]>();
  for (const item of items) {
    const key = keyOf(item);
    if (key === undefined) continue;
    const group = groups.get(key);
    if (group) group.push(item);
    else groups.set(key, [item]);
  }
  return groups;
}

const linkSerials = new WeakMap<GraphLink, number>();
let lastSerial = 0;

/** A number for a relationship object, the same for as long as it is held. */
function linkSerial(link: GraphLink): number {
  const serial = linkSerials.get(link) ?? ++lastSerial;
  linkSerials.set(link, serial);
  return serial;
}

/** Sets of nodes of one kind to stack so that a graph fits a phone. */
function looseSets(
  nodes: GraphNode[],
  links: DrawnLink[],
  groupOf: (node: GraphNode) => string,
  alikeKey: (node: GraphNode) => string | undefined,
): Array<[string, GraphNode[]]> {
  const groups = new Map(nodes.map((n) => [String(n.id), groupOf(n)]));
  const kinds = new Map<string, Set<string>>();
  const relate = (id: string, relation: unknown[]) =>
    kinds.set(id, (kinds.get(id) ?? new Set()).add(JSON.stringify(relation)));
  for (const l of links) {
    relate(l.source, ['out', l.type, groups.get(l.target)]);
    relate(l.target, ['in', l.type, groups.get(l.source)]);
  }
  /** Cards a set takes once those exactly alike are stacked. */
  const cardsOf = (members: GraphNode[]) =>
    [...groupBy(members, alikeKey).values()].reduce(
      (sum, like) => sum + (like.length < COMPACT_STACK_MIN ? like.length : 1),
      0,
    );
  const sets = [
    ...groupBy(nodes, (n) => {
      const own = kinds.get(String(n.id));
      return own && JSON.stringify([groupOf(n), [...own].sort()]);
    }),
  ].map(([key, members]) => ({ key, members, cards: cardsOf(members) }));
  let total =
    sets.reduce((sum, set) => sum + set.cards, 0) + nodes.length - kinds.size;
  const chosen: Array<[string, GraphNode[]]> = [];
  for (const { key, members, cards } of sets.sort(
    (a, b) => b.cards - a.cards,
  )) {
    if (total <= COMPACT_CARDS || cards < 2) break;
    if (members.length < COMPACT_STACK_MIN) continue;
    chosen.push([key, members]);
    total -= cards - 1;
  }
  return chosen;
}

/**
 * Draws many nodes as one stack. The reader's own folds come first, a stack for
 * each group at the far end. Then nodes that differ only in who they are (the
 * 140 dependencies of one repository) fold by themselves, except those named in
 * `open`. Nodes with no relationships are never folded: nothing says they
 * belong together. Links to nodes the graph does not hold are dropped.
 *
 * A relationship with an id of its own keeps its drawn id when the results are
 * refreshed, in any order. One without, or that shares its id with another, is
 * named for these results alone: nothing says which of the next it is.
 *
 * `compact` is for a phone: fewer alike make a stack, and if that still leaves
 * more cards than fit, so do nodes of one group with the same kinds of
 * relationship, largest set first, until it does. What folds that way depends on
 * the graph alone, so opening one stack never disturbs another.
 */
export function foldGraph(
  nodes: GraphNode[],
  links: GraphLink[],
  groupOf: (node: GraphNode) => string,
  { open, split, folds }: Folding = NO_FOLDING,
  compact = false,
): FoldedGraph {
  const stackMin = compact ? COMPACT_STACK_MIN : STACK_MIN;
  const known = new Set(nodes.map((n) => String(n.id)));
  const keyOf = (link: GraphLink) => {
    const own = link.neo4j_id ?? link.id;
    return own === undefined || own === null
      ? undefined
      : JSON.stringify([...linkEnds(link), link.type ?? null, own]);
  };
  const sharing = groupBy(links, keyOf);
  const drawn: DrawnLink[] = links.flatMap((link) => {
    const [source, target] = linkEnds(link);
    if (!known.has(source) || !known.has(target)) return [];
    const key = keyOf(link);
    const stable = key !== undefined && sharing.get(key)!.length === 1;
    return [
      {
        id: stable ? `edge:${key}` : `edge:#${linkSerial(link)}`,
        source,
        target,
        type: link.type,
        count: 1,
        original: link,
      },
    ];
  });

  const relations = new Map<string, string[]>();
  const relate = (id: string, relation: string) => {
    const list = relations.get(id);
    if (list) list.push(relation);
    else relations.set(id, [relation]);
  };
  for (const l of drawn) {
    relate(l.source, JSON.stringify(['out', l.type, l.target]));
    relate(l.target, JSON.stringify(['in', l.type, l.source]));
  }

  const stacks: GraphStack[] = [];
  const stackOf = new Map<string, string>();
  const stack = (id: string, members: GraphNode[], fold?: RelationFold) => {
    stacks.push({ id, group: groupOf(members[0]), members, fold });
    members.forEach((m) => stackOf.set(String(m.id), id));
  };

  for (const fold of folds) {
    const far = foldedNeighbours(fold, drawn);
    fold.except?.forEach((id) => far.delete(id));
    const byGroup = groupBy(nodes, (node) => {
      const id = String(node.id);
      return far.has(id) && !stackOf.has(id) ? groupOf(node) : undefined;
    });
    for (const [group, members] of byGroup) {
      if (members.length < 2) continue;
      stack(
        `stack:${JSON.stringify([fold.node, fold.type, fold.outgoing, group])}`,
        members,
        fold,
      );
    }
  }

  const alikeKey = (node: GraphNode) => {
    const own = relations.get(String(node.id));
    return own && JSON.stringify([groupOf(node), [...own].sort()]);
  };
  const opened = new Set(open);
  const free = (node: GraphNode) =>
    !opened.has(String(node.id)) && !stackOf.has(String(node.id));

  if (compact) {
    const apart = new Set(split);
    for (const [key, all] of looseSets(nodes, drawn, groupOf, alikeKey)) {
      const members = all.filter((n) => free(n) && !apart.has(String(n.id)));
      if (members.length < stackMin) continue;
      stack(`stack:${key}`, members);
      stacks[stacks.length - 1].loose = new Set(members.map(alikeKey)).size > 1;
    }
  }

  for (const members of groupBy(nodes.filter(free), alikeKey).values()) {
    if (members.length < stackMin) continue;
    stack(`stack:${String(members[0].id)}`, members);
  }
  if (stacks.length === 0) return { nodes, stacks, links: drawn, stackOf };

  const bundles = new Map<string, DrawnLink>();
  const kept: DrawnLink[] = [];
  for (const l of drawn) {
    const source = stackOf.get(l.source) ?? l.source;
    const target = stackOf.get(l.target) ?? l.target;
    if (source === l.source && target === l.target) {
      kept.push(l);
      continue;
    }
    const key = JSON.stringify([source, target, l.type]);
    const bundle = bundles.get(key);
    if (bundle) bundle.count += 1;
    else {
      bundles.set(key, {
        id: `bundle:${key}`,
        source,
        target,
        type: l.type,
        count: 1,
      });
    }
  }
  return {
    nodes: nodes.filter((n) => !stackOf.has(String(n.id))),
    stacks,
    links: [...kept, ...bundles.values()],
    stackOf,
  };
}

/** The folding with a node's relationships of one type drawn as stacks. */
export function withFold(
  folding: Folding,
  fold: RelationFold,
  neighbours: ReadonlySet<string>,
): Folding {
  return {
    ...folding,
    open: folding.open.filter((id) => !neighbours.has(id)),
    folds: [...folding.folds.filter((f) => !sameFold(f, fold)), fold],
  };
}

/**
 * The folding with every stack that holds one of `ids` opened. Nodes let out of
 * the reader's fold may be alike enough to fold again by themselves, so those
 * are kept open too. With `only`, just `ids` leave their stacks, unless too few
 * would be left behind to make one.
 */
export function withOpened(
  folding: Folding,
  ids: ReadonlySet<string>,
  refold: (folding: Folding) => FoldedGraph,
  only = false,
): Folding {
  const holding = (graph: FoldedGraph, of: ReadonlySet<string>) =>
    graph.stacks.filter((s) => s.members.some((m) => of.has(String(m.id))));
  let next = folding;
  let wanted = ids;
  // Each pass takes nodes out of a fold, drops one or opens nodes, so this ends.
  for (;;) {
    const graph = refold(next);
    const stacks = holding(graph, wanted);
    if (stacks.length === 0) return next;
    const members = only
      ? [...ids]
      : stacks.flatMap((s) => s.members.map((m) => String(m.id)));
    wanted = new Set([...wanted, ...members]);
    const own = stacks.flatMap((s) => (s.fold ? [s.fold] : []));
    if (only && own.length > 0) {
      const inside = groupBy(
        graph.stacks.filter((s) => s.fold),
        (s) => foldKey(s.fold!),
      );
      next = {
        ...next,
        folds: next.folds.flatMap((f) => {
          if (!own.some((o) => sameFold(f, o))) return [f];
          const left = inside
            .get(foldKey(f))!
            .some((s) => s.members.some((m) => !ids.has(String(m.id))));
          return left
            ? [{ ...f, except: [...new Set([...(f.except ?? []), ...ids])] }]
            : [];
        }),
      };
      continue;
    }
    next =
      own.length > 0
        ? {
            ...next,
            folds: next.folds.filter((f) => !own.some((o) => sameFold(f, o))),
          }
        : { ...next, open: [...new Set([...next.open, ...members])] };
  }
}

// ─── Layers ──────────────────────────────────────────────────────────────────

const CARD_GAP = 7;
const CARD_MIN_WIDTH = 120;
const CARD_MAX_WIDTH = 300;
const CARD_HEIGHT = 46;

/**
 * A card wide enough for its name and group, within bounds. A stack's has room
 * for its icon too.
 */
export function cardSize(name: string, group: string, stack = false): Size {
  const text = Math.max(name.length * 8.8, group.length * 7) + (stack ? 26 : 0);
  return {
    width: Math.round(
      Math.min(CARD_MAX_WIDTH, Math.max(CARD_MIN_WIDTH, text + 48)),
    ),
    height: CARD_HEIGHT,
  };
}

export interface LayeredLayout {
  /** Centre of each node. */
  centres: Map<string, Point>;
  /**
   * For a relationship that passes one or more layers, the points it goes
   * through to avoid the cards there, by link id.
   */
  routes: Map<string, Point[]>;
  /** Cards in the fullest layer. */
  rows: number;
  layers: number;
  width: number;
  height: number;
}

/**
 * Most work to give dagre: its nodes, and every layer a relationship crosses,
 * since it sets a stand-in on each.
 */
const DAGRE_MAX_WORK = 900;

/** Each node's layer: one past the furthest of those that lead to it. */
function rankNodes(ids: string[], links: DrawnLink[]): Map<string, number> {
  const next = new Map<string, string[]>(ids.map((id) => [id, []]));
  for (const l of links) {
    if (l.source !== l.target) next.get(l.source)?.push(l.target);
  }
  // Depth first, without recursion. A link to a node still open closes a cycle
  // and is left out, so what remains has an order: the reverse of finishing.
  const state = new Map<string, 'open' | 'done'>();
  const ahead = new Map<string, string[]>(ids.map((id) => [id, []]));
  const finished: string[] = [];
  for (const root of ids) {
    if (state.has(root)) continue;
    state.set(root, 'open');
    const path = [{ id: root, at: 0 }];
    while (path.length > 0) {
      const here = path[path.length - 1];
      const target = next.get(here.id)![here.at++];
      if (target === undefined) {
        state.set(here.id, 'done');
        finished.push(here.id);
        path.pop();
      } else if (state.get(target) !== 'open') {
        ahead.get(here.id)!.push(target);
        if (!state.has(target)) {
          state.set(target, 'open');
          path.push({ id: target, at: 0 });
        }
      }
    }
  }
  const ranks = new Map(ids.map((id) => [id, 0]));
  for (const id of finished.reverse()) {
    for (const target of ahead.get(id)!) {
      ranks.set(target, Math.max(ranks.get(target)!, ranks.get(id)! + 1));
    }
  }
  return ranks;
}

/**
 * Each node's distance from where its relationships start. A tangle has a long
 * way round to most nodes, so the shortest keeps the layers few.
 */
function distances(ids: string[], links: DrawnLink[]): Map<string, number> {
  const next = new Map<string, string[]>(ids.map((id) => [id, []]));
  const led = new Set<string>();
  for (const l of links) {
    if (l.source === l.target) continue;
    next.get(l.source)?.push(l.target);
    led.add(l.target);
  }
  const found = new Map<string, number>();
  const spread = (starts: string[]) => {
    starts.forEach((id) => found.set(id, 0));
    for (let here = starts; here.length > 0; ) {
      const further: string[] = [];
      for (const id of here) {
        for (const target of next.get(id)!) {
          if (found.has(target)) continue;
          found.set(target, found.get(id)! + 1);
          further.push(target);
        }
      }
      here = further;
    }
  };
  spread(ids.filter((id) => !led.has(id)));
  // What only leads round to itself starts from its busiest node.
  const busiest = [...ids].sort(
    (a, b) => next.get(b)!.length - next.get(a)!.length,
  );
  for (const id of busiest) if (!found.has(id)) spread([id]);
  return found;
}

/** Layers for a graph too tangled for dagre: near neighbours, no routes. */
function simpleCentres(
  sizes: Map<string, Size>,
  links: DrawnLink[],
  ranksep: number,
): Map<string, Point> {
  const ranks = distances([...sizes.keys()], links);
  const layers = [
    ...groupBy([...sizes.keys()], (id) => String(ranks.get(id))).values(),
  ].sort((a, b) => ranks.get(a[0])! - ranks.get(b[0])!);
  const near = new Map<string, string[]>(
    [...sizes.keys()].map((id) => [id, []]),
  );
  for (const l of links) {
    near.get(l.source)?.push(l.target);
    near.get(l.target)?.push(l.source);
  }
  // A few sweeps that put each node level with the average of its neighbours.
  const level = new Map<string, number>();
  const number = (layer: string[]) =>
    layer.forEach((id, i) => level.set(id, i - (layer.length - 1) / 2));
  layers.forEach(number);
  for (let sweep = 0; sweep < 4; sweep++) {
    for (const layer of layers) {
      const pull = new Map(
        layer.map((id) => {
          const own = near.get(id)!;
          const sum = own.reduce((total, n) => total + level.get(n)!, 0);
          return [id, own.length > 0 ? sum / own.length : level.get(id)!];
        }),
      );
      layer.sort((a, b) => pull.get(a)! - pull.get(b)!);
      number(layer);
    }
  }
  const centres = new Map<string, Point>();
  let left = 0;
  for (const layer of layers) {
    const width = Math.max(...layer.map((id) => sizes.get(id)!.width));
    layer.forEach((id) =>
      centres.set(id, {
        x: left + width / 2,
        y: level.get(id)! * (sizes.get(id)!.height + CARD_GAP),
      }),
    );
    left += width + ranksep;
  }
  return centres;
}

export function layeredLayout(
  sizes: Map<string, Size>,
  links: DrawnLink[],
  labelled: boolean,
): LayeredLayout {
  const ranks = rankNodes([...sizes.keys()], links);
  const span = links.reduce(
    (sum, l) =>
      sum + Math.abs((ranks.get(l.target) ?? 0) - (ranks.get(l.source) ?? 0)),
    0,
  );
  const ranksep = labelled ? 170 : 140;
  if (sizes.size + span > DAGRE_MAX_WORK) {
    return measure(sizes, simpleCentres(sizes, links, ranksep), new Map());
  }

  const g = new dagre.graphlib.Graph({ multigraph: true });
  g.setGraph({
    rankdir: 'LR',
    nodesep: CARD_GAP,
    edgesep: 4,
    ranksep,
  });
  g.setDefaultEdgeLabel(() => ({}));
  sizes.forEach((size, id) => g.setNode(id, { ...size }));
  for (const l of links) {
    if (l.source !== l.target) g.setEdge(l.source, l.target, {}, l.id);
  }
  dagre.layout(g);

  const centres = new Map<string, Point>();
  sizes.forEach((_, id) => {
    const { x, y } = g.node(id) as unknown as Point;
    centres.set(id, { x, y });
  });
  const routes = new Map<string, Point[]>();
  for (const l of links) {
    if (l.source === l.target) continue;
    const points = (
      g.edge(l.source, l.target, l.id) as { points?: Point[] } | undefined
    )?.points;
    // One interior point is the midpoint of a relationship between
    // neighbouring layers, which has nothing to avoid.
    const via = points?.slice(1, -1) ?? [];
    if (via.length > 1) routes.set(l.id, via);
  }
  return measure(sizes, centres, routes);
}

/** A layout's extent, from where its nodes are. */
function measure(
  sizes: Map<string, Size>,
  centres: Map<string, Point>,
  routes: Map<string, Point[]>,
): LayeredLayout {
  const perLayer = new Map<number, number>();
  let left = Infinity;
  let right = -Infinity;
  let top = Infinity;
  let bottom = -Infinity;
  sizes.forEach((size, id) => {
    const { x, y } = centres.get(id)!;
    const layer = Math.round(x);
    perLayer.set(layer, (perLayer.get(layer) ?? 0) + 1);
    left = Math.min(left, x - size.width / 2);
    right = Math.max(right, x + size.width / 2);
    top = Math.min(top, y - size.height / 2);
    bottom = Math.max(bottom, y + size.height / 2);
  });
  return {
    centres,
    routes,
    rows: Math.max(0, ...perLayer.values()),
    layers: perLayer.size,
    width: sizes.size > 0 ? right - left : 0,
    height: sizes.size > 0 ? bottom - top : 0,
  };
}

/** A layered layout of cards, each as wide as the widest in its layer. */
export function layCards(
  cards: Array<{ id: string; name: string; group: string; members?: number }>,
  links: DrawnLink[],
  labelled: boolean,
): LayeredLayout & { sizes: Map<string, Size> } {
  const sizes = new Map(
    cards.map((c) => [c.id, cardSize(c.name, c.group, Boolean(c.members))]),
  );
  const layout = layeredLayout(sizes, links, labelled);
  const widest = new Map<number, number>();
  const layerOf = (id: string) => Math.round(layout.centres.get(id)!.x);
  sizes.forEach(({ width }, id) =>
    widest.set(layerOf(id), Math.max(widest.get(layerOf(id)) ?? 0, width)),
  );
  sizes.forEach((size, id) =>
    sizes.set(id, { ...size, width: widest.get(layerOf(id))! }),
  );
  return { sizes, ...layout };
}

// ─── Layers, on a phone ──────────────────────────────────────────────────────

/** Two cards and the space between them span the chart. */
const HALF_WIDTH = 170;
const ROW_GAP = 18;
const COLUMN_GAP = 10;
export const LAYER_GAP = 46;
/** From the cards' edge to the line that runs down beside them. */
const GUTTER = 12;
/** Most cards in a layer for a long name to get a row of its own. */
const ROOMY_LAYER = 6;

/** How relationships run in a chart whose layers go down the page. */
export interface DownRoute {
  /** Nothing is in the way: the source is in the row above. */
  direct: boolean;
  /** Where the lines run past the rows in between. */
  left: number;
  right: number;
  /**
   * What to call the lines that meet at the target, on one of them. Only the
   * first row of a layer has room above it for a name.
   */
  label?: string;
  /** How wide that may be before it runs into the next column's. */
  labelRoom: number;
}

/**
 * Layers from top to bottom, for a panel too narrow to set them side by side.
 * Cards go two across, or one where a name needs the width.
 */
export function layCardsDown(
  cards: Array<{ id: string; name: string; group: string; members?: number }>,
  links: DrawnLink[],
): LayeredLayout & { sizes: Map<string, Size>; down: Map<string, DownRoute> } {
  const across = layCards(cards, links, false);
  const layerOf = (id: string) => Math.round(across.centres.get(id)!.x);
  const layers = [
    ...groupBy(cards, (c) => String(layerOf(c.id))).values(),
  ].sort((a, b) => layerOf(a[0].id) - layerOf(b[0].id));
  const full = 2 * HALF_WIDTH + COLUMN_GAP;
  const sizes = new Map<string, Size>();
  const centres = new Map<string, Point>();
  const rowOf = new Map<string, number>();
  const leading = new Set<string>();
  let row = 0;
  let y = 0;
  for (const layer of layers) {
    layer.sort(
      (a, b) => across.centres.get(a.id)!.y - across.centres.get(b.id)!.y,
    );
    const wide = (c: (typeof cards)[number]) =>
      layer.length <= ROOMY_LAYER &&
      cardSize(c.name, c.group, Boolean(c.members)).width > HALF_WIDTH + 24;
    // Narrow ones first, so that they pair up.
    const narrow = layer.filter((c) => !wide(c));
    const rows: (typeof cards)[] = [];
    for (let i = 0; i < narrow.length; i += 2)
      rows.push(narrow.slice(i, i + 2));
    rows.push(...layer.filter(wide).map((c) => [c]));
    rows.forEach((members, i) => {
      if (row > 0) y += CARD_HEIGHT + (i === 0 ? LAYER_GAP : ROW_GAP);
      members.forEach((c, column) => {
        const width = wide(c) ? full : HALF_WIDTH;
        const alone = members.length === 1;
        sizes.set(c.id, { width, height: CARD_HEIGHT });
        centres.set(c.id, {
          x: alone ? 0 : (column - 0.5) * (HALF_WIDTH + COLUMN_GAP),
          y,
        });
        rowOf.set(c.id, row);
        if (i === 0) leading.add(c.id);
      });
      row += 1;
    });
  }
  // Lines of one type merge on the way in, so they are counted together.
  const labels = new Map<string, string>();
  groupBy(links, (l) => (leading.has(l.target) ? l.target : undefined)).forEach(
    (incoming) => {
      const [most] = [...groupBy(incoming, (l) => l.type).values()]
        .map((of) => ({ of, count: of.reduce((sum, l) => sum + l.count, 0) }))
        .sort((a, b) => b.count - a.count);
      if (!most) return;
      const { id, type } = most.of[0];
      labels.set(id, most.count > 1 ? `${type} ×${most.count}` : String(type));
    },
  );
  const down = new Map(
    links.map((l) => [
      l.id,
      {
        direct: rowOf.get(l.target) === rowOf.get(l.source)! + 1,
        left: -full / 2 - GUTTER,
        right: full / 2 + GUTTER,
        label: labels.get(l.id),
        labelRoom:
          centres.get(l.target)?.x === 0 ? full : HALF_WIDTH + COLUMN_GAP,
      },
    ]),
  );
  return {
    centres,
    sizes,
    down,
    routes: new Map(),
    rows: 2,
    layers: layers.length,
    width: full + 2 * GUTTER,
    height: cards.length > 0 ? y + CARD_HEIGHT : 0,
  };
}

/** Most nodes worth trying in layers unasked. */
const LAYERS_MAX_NODES = 120;
/**
 * Most relationships worth trying in layers unasked. The lines take room of
 * their own between the cards, so with more than this the chart is always too
 * tall, and working that out is slow.
 */
const LAYERS_MAX_LINKS = 160;
/** Widest chart of layers that still reads in one panel. */
const LAYERS_MAX_WIDTH = 1500;

/** Whether a graph is small enough for layers to be worth working out. */
export function mayLayer(nodeCount: number, linkCount: number): boolean {
  return (
    linkCount > 0 &&
    nodeCount <= LAYERS_MAX_NODES &&
    linkCount <= LAYERS_MAX_LINKS
  );
}

/** The layout a graph opens in: layers whenever its cards would be readable. */
export function preferredLayout(
  layered: Pick<LayeredLayout, 'layers' | 'width' | 'height'>,
  maxHeight: number,
): GraphLayout {
  return layered.layers > 1 &&
    layered.height <= maxHeight &&
    layered.width <= LAYERS_MAX_WIDTH
    ? 'layers'
    : 'stars';
}

// ─── Stars ───────────────────────────────────────────────────────────────────

interface Star extends SimulationNodeDatum {
  id: string;
  radius: number;
}

/** Centre of each node once the graph settles. The same graph settles alike. */
export function starLayout(
  diameters: Map<string, number>,
  links: Array<{ source: string; target: string }>,
): Map<string, Point> {
  const stars: Star[] = [...diameters].map(([id, d]) => ({
    id,
    radius: d / 2,
  }));
  const known = links.filter(
    (l) =>
      l.source !== l.target &&
      diameters.has(l.source) &&
      diameters.has(l.target),
  );
  const radius = (id: string) => (diameters.get(id) ?? 0) / 2;
  forceSimulation(stars)
    .force(
      'link',
      forceLink<Star, { source: string | Star; target: string | Star }>(
        known.map(({ source, target }) => ({ source, target })),
      )
        .id((star) => star.id)
        .distance((l) => {
          const [a, b] = linkEnds(l as unknown as GraphLink);
          return 70 + radius(a) + radius(b);
        }),
    )
    .force('charge', forceManyBody<Star>().strength(-420).distanceMax(700))
    .force(
      'collide',
      forceCollide<Star>((star) => star.radius + 14),
    )
    // Panels are wider than tall, so the graph is held in more loosely across.
    .force('x', forceX<Star>(0).strength(0.045))
    .force('y', forceY<Star>(0).strength(0.09))
    .stop()
    .tick(stars.length > 800 ? 120 : 300);
  return new Map(stars.map((s) => [s.id, { x: s.x ?? 0, y: s.y ?? 0 }]));
}
