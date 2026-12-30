import { type GraphLink, type GraphNode, linkEnds } from './graphData';

/** A node's dot: the smallest a leaf can be and still be a target. */
export const DOT_MIN = 14;
/** The largest a hub grows, so it never crowds the names around it. */
const DOT_MAX = 40;
export const NODE_LABEL_FONT_SIZE = 12;
export const NODE_LABEL_GAP = 6;
const NODE_LABEL_MAX_CHARS = 22;
/** Rough advance of one character of a node name, in px. */
const NODE_LABEL_CHAR_WIDTH = NODE_LABEL_FONT_SIZE * 0.56;
/** Room a relationship label leaves at each end of its edge, past the dots. */
const EDGE_LABEL_CLEARANCE = 4;
/** Length of the arrowhead at an edge's target, in px. */
export const EDGE_ARROW_LENGTH = 8;
/**
 * Stroke patterns that tell relationship types apart, in the order types are
 * listed (most common first): colour already belongs to the node groups.
 */
const RELATIONSHIP_DASHES = [undefined, '6 3', '1.5 3', '8 3 1.5 3', '3 3'];

export type LabelSide = 'right' | 'left' | 'below' | 'above';

/** A dot's diameter from its degree: hubs grow, by square root so a hub of
 *  forty is not ten times a node of four. */
export function dotDiameter(degree: number): number {
  return Math.round(Math.min(DOT_MAX, DOT_MIN + 4 * Math.sqrt(degree)));
}

/** A name cut to fit: a URL loses its front, since its end tells it apart. */
export function shortNodeLabel(
  name: string,
  max = NODE_LABEL_MAX_CHARS,
): string {
  const url = /^https?:\/\/(.+)$/.exec(name)?.[1];
  if (url) {
    return url.length > max ? `…${url.slice(1 - max)}` : url;
  }
  return name.length > max ? `${name.slice(0, max - 1)}…` : name;
}

/** A cell of the grid names are placed on: around the size of a short name. */
const GRID_WIDTH = 64;
const GRID_HEIGHT = 24;

/** Best-connected nodes whose name is drawn even over a smaller dot. */
const LANDMARKS = 6;
/** Fewest relationships that make a node a landmark. */
const LANDMARK_DEGREE = 3;

/** Boxes by the cells they touch, so a new one is held to its neighbours only. */
class BoxGrid {
  private readonly cells = new Map<
    number,
    Array<{ id: string; box: LabelBox }>
  >();

  /** Calls `visit` for each cell a box touches, until it returns true. */
  private some(box: LabelBox, visit: (cell: number) => boolean): boolean {
    const right = Math.floor(box.right / GRID_WIDTH);
    const bottom = Math.floor(box.bottom / GRID_HEIGHT);
    for (let x = Math.floor(box.left / GRID_WIDTH); x <= right; x++) {
      for (let y = Math.floor(box.top / GRID_HEIGHT); y <= bottom; y++) {
        // Two cells may share a number; what is in them is compared anyway.
        if (visit(x * 65537 + y)) return true;
      }
    }
    return false;
  }

  add(id: string, box: LabelBox): void {
    this.some(box, (cell) => {
      const held = this.cells.get(cell);
      if (held) held.push({ id, box });
      else this.cells.set(cell, [{ id, box }]);
      return false;
    });
  }

  /** Whether a box covers any here, other than `except`'s own. */
  covers(box: LabelBox, except?: string): boolean {
    return this.some(box, (cell) =>
      Boolean(
        this.cells
          .get(cell)
          ?.some((o) => o.id !== except && boxOverlap(box, o.box) > 0),
      ),
    );
  }
}

/** Where a node's name goes: a side of its dot, or null when none is clear. */
export interface NamePlace {
  side: LabelSide | null;
  box?: LabelBox;
}

interface Named {
  id: string;
  label: string;
  degree: number;
}

/** Names placed with nothing lit, and what it takes to light some of them. */
export interface PlacedNames {
  places: Map<string, NamePlace>;
  /** Best connected first. */
  order: Named[];
  dots: BoxGrid;
  centres: Map<string, { x: number; y: number }>;
  diameters: Map<string, number>;
}

/** Where a name could go around its dot, best first. */
function nameCandidates(
  label: string,
  c: { x: number; y: number },
  r: number,
): Array<{ side: LabelSide; box: LabelBox }> {
  const width = shortNodeLabel(label).length * NODE_LABEL_CHAR_WIDTH + 4;
  const half = NODE_LABEL_FONT_SIZE / 2 + 2;
  const beside = { top: c.y - half, bottom: c.y + half };
  const across = { left: c.x - width / 2, right: c.x + width / 2 };
  const right = c.x + r + NODE_LABEL_GAP;
  const left = c.x - r - NODE_LABEL_GAP;
  const below = c.y + r + 2;
  const above = c.y - r - 2;
  return [
    { side: 'right', box: { ...beside, left: right, right: right + width } },
    { side: 'left', box: { ...beside, left: left - width, right: left } },
    { side: 'below', box: { ...across, top: below, bottom: below + 2 * half } },
    { side: 'above', box: { ...across, top: above - 2 * half, bottom: above } },
  ];
}

/** Places `nodes` in the order given, adding each name's box to `placed`. */
function placeInOrder(
  nodes: Named[],
  { dots, centres, diameters }: Omit<PlacedNames, 'places' | 'order'>,
  placed: BoxGrid,
): Map<string, NamePlace> {
  return new Map(
    nodes.map((node, rank): [string, NamePlace] => {
      const c = centres.get(node.id);
      if (!c) return [node.id, { side: null }];
      const r = (diameters.get(node.id) ?? DOT_MIN) / 2;
      const uncovered = nameCandidates(node.label, c, r).filter(
        ({ box }) => !placed.covers(box),
      );
      const clear = uncovered.find(({ box }) => !dots.covers(box, node.id));
      const landmark = rank < LANDMARKS && node.degree >= LANDMARK_DEGREE;
      const place = clear ?? (landmark ? uncovered[0] : undefined);
      if (place) placed.add(node.id, place.box);
      return [node.id, place ?? { side: null }];
    }),
  );
}

/**
 * Which side of each dot its name goes on, or null when no side is clear.
 * Everything is in screen pixels: names keep their size as the chart zooms, so
 * zooming in clears room for more of them. The best connected are placed
 * first. A name never covers another name, nor another dot unless it is a
 * landmark's.
 */
export function placeNodeLabels(
  nodes: Named[],
  centres: Map<string, { x: number; y: number }>,
  diameters: Map<string, number>,
): PlacedNames {
  const dots = new BoxGrid();
  for (const { id } of nodes) {
    const c = centres.get(id);
    const r = (diameters.get(id) ?? DOT_MIN) / 2;
    if (c) {
      dots.add(id, {
        left: c.x - r,
        right: c.x + r,
        top: c.y - r,
        bottom: c.y + r,
      });
    }
  }
  const order = [...nodes].sort(
    (a, b) => b.degree - a.degree || a.label.length - b.label.length,
  );
  const field = { dots, centres, diameters };
  return { ...field, order, places: placeInOrder(order, field, new BoxGrid()) };
}

/**
 * The same names with some lit. Those are placed first; the rest stay where
 * they were, and go only where a lit name now is.
 */
export function lightNodeLabels(
  names: PlacedNames,
  lit: ReadonlySet<string>,
): Map<string, NamePlace> {
  if (lit.size === 0) return names.places;
  const taken = new BoxGrid();
  const places = placeInOrder(
    names.order.filter(({ id }) => lit.has(id)),
    names,
    taken,
  );
  names.places.forEach((place, id) => {
    if (lit.has(id)) return;
    const covered = place.box && taken.covers(place.box);
    places.set(id, covered ? { side: null } : place);
  });
  return places;
}

// The type floor (fontSizeMin), in px: the offset below is arithmetic on it.
export const RELATIONSHIP_LABEL_FONT_SIZE = 11;
/** Rough advance of one character of a relationship label, in px. */
export const LABEL_CHAR_WIDTH = RELATIONSHIP_LABEL_FONT_SIZE * 0.58;
const RELATIONSHIP_LABEL_GAP = 2;
export const RELATIONSHIP_LABEL_OFFSET =
  RELATIONSHIP_LABEL_FONT_SIZE / 2 + RELATIONSHIP_LABEL_GAP;
export function relationshipLabelTransform(
  sourceX: number,
  sourceY: number,
  targetX: number,
  targetY: number,
  labelX: number,
  labelY: number,
  offset = RELATIONSHIP_LABEL_OFFSET,
): string {
  const rawAngle =
    (Math.atan2(targetY - sourceY, targetX - sourceX) * 180) / Math.PI;
  let readableAngle =
    rawAngle > 90 || rawAngle < -90 ? rawAngle + 180 : rawAngle;
  if (readableAngle >= 360) readableAngle -= 360;
  if (readableAngle <= -360) readableAngle += 360;

  const dx = targetX - sourceX;
  const dy = targetY - sourceY;
  const distance = Math.max(Math.sqrt(dx * dx + dy * dy), 1);
  let offsetX = (dy / distance) * offset;
  let offsetY = (-dx / distance) * offset;
  if (offsetY > 0) {
    offsetX *= -1;
    offsetY *= -1;
  }

  return `translate(-50%, -50%) translate(${labelX + offsetX}px, ${labelY + offsetY}px) rotate(${readableAngle}deg)`;
}

/** How many relationships touch each node. */
export function nodeDegrees(graphLinks: GraphLink[]): Map<string, number> {
  const degrees = new Map<string, number>();
  for (const l of graphLinks) {
    for (const id of linkEnds(l)) {
      degrees.set(id, (degrees.get(id) ?? 0) + 1);
    }
  }
  return degrees;
}

/** Each node's dot diameter, from its degree. */
export function nodeDiameters(
  graphNodes: GraphNode[],
  graphLinks: GraphLink[],
): Map<string, number> {
  const degrees = nodeDegrees(graphLinks);
  return new Map(
    graphNodes.map((n) => [
      String(n.id),
      dotDiameter(degrees.get(String(n.id)) ?? 0),
    ]),
  );
}

/** Positions along an edge a label may take, best first. */
const LABEL_POSITIONS = [0.5, 0.42, 0.58, 0.36, 0.64, 0.3, 0.7];

export interface LabelBox {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

function boxOverlap(a: LabelBox, b: LabelBox): number {
  const x = Math.min(a.right, b.right) - Math.max(a.left, b.left);
  const y = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
  return x > 0 && y > 0 ? x * y : 0;
}

/**
 * The relationship label for each edge, where along it the label sits, and
 * whether it waits for the edge to be selected.
 *
 * Edges between the same two nodes are drawn over each other, so only the
 * first carries a label, naming every relationship between the pair (`REST ×2`,
 * `reads · writes`). Labels are then placed shortest edge first, since a short
 * edge has the fewest places to put one: each takes the first position along
 * its edge that clears the labels already placed and the nodes. A label with
 * no clear position is shown only while its edge is selected, rather than
 * printed over another. Edges that are not `wanted` are passed over, since
 * placing thousands takes long enough to feel.
 */
export function placeEdgeLabels(
  graphLinks: GraphLink[],
  centres: Map<string, { x: number; y: number }>,
  diameters: Map<string, number> = new Map(),
  obstacles: LabelBox[] = [],
  wanted: (index: number) => boolean = () => true,
): Array<{ label: string | undefined; labelT: number; labelHidden: boolean }> {
  const endpoints = graphLinks.map(linkEnds);
  const pairKey = ([a, b]: string[]) =>
    a < b ? `${a}\u0000${b}` : `${b}\u0000${a}`;

  const pairLabels = new Map<string, string[]>();
  const pairOwner = new Map<string, number>();
  endpoints.forEach((ends, i) => {
    const key = pairKey(ends);
    if (!pairOwner.has(key)) pairOwner.set(key, i);
    const type = graphLinks[i].type;
    if (!type) return;
    const held = pairLabels.get(key);
    if (held) held.push(type);
    else pairLabels.set(key, [type]);
  });
  const labelFor = (i: number): string | undefined => {
    const key = pairKey(endpoints[i]);
    if (pairOwner.get(key) !== i) return undefined;
    const counts = new Map<string, number>();
    (pairLabels.get(key) ?? []).forEach((t) =>
      counts.set(t, (counts.get(t) ?? 0) + 1),
    );
    if (counts.size === 0) return undefined;
    return [...counts].map(([t, n]) => (n > 1 ? `${t} ×${n}` : t)).join(' · ');
  };

  const centre = (id: string) => centres.get(id);
  const nodeBoxes: LabelBox[] = [
    ...[...centres.entries()].map(([id, c]) => {
      const r = (diameters.get(id) ?? DOT_MIN) / 2;
      return { left: c.x - r, right: c.x + r, top: c.y - r, bottom: c.y + r };
    }),
  ];

  const results: Array<{
    label: string | undefined;
    labelT: number;
    labelHidden: boolean;
  }> = endpoints.map((_, i) => ({
    label: labelFor(i),
    labelT: 0.5,
    labelHidden: false,
  }));
  const lengthOf = (i: number) => {
    const from = centre(endpoints[i][0]);
    const to = centre(endpoints[i][1]);
    return from && to ? Math.hypot(to.x - from.x, to.y - from.y) : 0;
  };
  const order = results
    .map((_, i) => i)
    .filter((i) => results[i].label !== undefined && wanted(i))
    .sort((a, b) => lengthOf(a) - lengthOf(b));

  // The node names already drawn: a relationship label may not cover one.
  const placed: LabelBox[] = [...obstacles];
  for (const i of order) {
    const label = results[i].label!;
    const from = centre(endpoints[i][0]);
    const to = centre(endpoints[i][1]);
    if (!from || !to) continue;

    const dx = to.x - from.x;
    const dy = to.y - from.y;
    const length = Math.max(Math.hypot(dx, dy), 1);
    const cos = Math.abs(dx / length);
    const sin = Math.abs(dy / length);
    const width = label.length * LABEL_CHAR_WIDTH + 4;
    const height = RELATIONSHIP_LABEL_FONT_SIZE + 4;
    // The label's footprint once rotated onto the edge, as an upright box.
    const halfW = (width * cos + height * sin) / 2;
    const halfH = (width * sin + height * cos) / 2;

    // A label sits on the stretch of line between the dots, clear of the
    // arrowhead; a label longer than that stretch waits for focus.
    const start = (diameters.get(endpoints[i][0]) ?? DOT_MIN) / 2;
    const end =
      length -
      (diameters.get(endpoints[i][1]) ?? DOT_MIN) / 2 -
      EDGE_ARROW_LENGTH;
    const fits = (t: number) =>
      t * length - width / 2 >= start + EDGE_LABEL_CLEARANCE &&
      t * length + width / 2 <= end - EDGE_LABEL_CLEARANCE;

    // The best position on the clear stretch, and the least crowded one
    // anywhere: a held-back label takes the latter when focus shows it.
    type Spot = { t: number; labels: number; nodes: number; box: LabelBox };
    const better = (a: Spot, b: Spot | undefined) =>
      !b || a.labels < b.labels || (a.labels === b.labels && a.nodes < b.nodes);
    let best: Spot | undefined;
    let fallback: Spot | undefined;
    for (const t of LABEL_POSITIONS) {
      const x = from.x + dx * t;
      const y = from.y + dy * t;
      const box = {
        left: x - halfW,
        right: x + halfW,
        top: y - halfH,
        bottom: y + halfH,
      };
      const spot = {
        t,
        box,
        labels: placed.reduce((sum, o) => sum + boxOverlap(box, o), 0),
        nodes: nodeBoxes.reduce((sum, n) => sum + boxOverlap(box, n), 0),
      };
      if (better(spot, fallback)) fallback = spot;
      if (fits(t) && better(spot, best)) best = spot;
      if (best && best.labels === 0 && best.nodes === 0) break;
    }
    if (best && best.labels === 0) {
      results[i].labelT = best.t;
      placed.push(best.box);
    } else {
      results[i].labelT = (best ?? fallback)?.t ?? 0.5;
      results[i].labelHidden = true;
    }
  }
  return results;
}

/**
 * The relationship types in a graph, most common first (ties by name), with
 * how many relationships of each there are and the stroke that draws them.
 */
export function relationshipTypes(
  graphLinks: GraphLink[],
): Array<{ type: string; count: number; dash: string | undefined }> {
  const counts = new Map<string, number>();
  for (const l of graphLinks) {
    if (l.type) counts.set(l.type, (counts.get(l.type) ?? 0) + 1);
  }
  const single = counts.size < 2;
  return [...counts]
    .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
    .map(([type, count], i) => ({
      type,
      count,
      dash: single
        ? undefined
        : RELATIONSHIP_DASHES[i % RELATIONSHIP_DASHES.length],
    }));
}
