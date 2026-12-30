import type { Point } from './graphLayout';

/** Gap between the curves of relationships that join the same two nodes. */
const PARALLEL_GAP = 22;

export interface EdgeShape {
  path: string;
  /** The arrow's tip, and the direction it points in, in degrees. */
  tip: Point & { angle: number };
  /** Where a label sits, a fraction `t` of the way along. */
  labelAt: (t: number) => Point;
}

/** How far the `index`th of `count` relationships between a pair bows out. */
export function parallelBend(index: number, count: number): number {
  return (index - (count - 1) / 2) * PARALLEL_GAP;
}

const degrees = (dx: number, dy: number) =>
  (Math.atan2(dy, dx) * 180) / Math.PI;

/** From one star's rim to another's, bowed by `bend` when they share a pair. */
export function starEdge(
  from: Point,
  to: Point,
  fromRadius: number,
  toRadius: number,
  bend: number,
  arrow: number,
): EdgeShape {
  const dx = to.x - from.x;
  const dy = to.y - from.y;
  const length = Math.max(Math.hypot(dx, dy), 1);
  // A quadratic reaches half way to its control point, hence twice the bend.
  const control = {
    x: (from.x + to.x) / 2 - (dy / length) * bend * 2,
    y: (from.y + to.y) / 2 + (dx / length) * bend * 2,
  };
  const rim = (centre: Point, radius: number) => {
    const cx = control.x - centre.x;
    const cy = control.y - centre.y;
    const d = Math.max(Math.hypot(cx, cy), 1);
    return { x: centre.x + (cx / d) * radius, y: centre.y + (cy / d) * radius };
  };
  const start = rim(from, fromRadius + 2);
  const tip = rim(to, toRadius + 2);
  const end = rim(to, toRadius + 2 + arrow);
  return {
    path: `M${start.x},${start.y} Q${control.x},${control.y} ${end.x},${end.y}`,
    tip: { ...tip, angle: degrees(tip.x - end.x, tip.y - end.y) },
    labelAt: (t) => ({
      x: from.x * (1 - t) ** 2 + 2 * control.x * t * (1 - t) + to.x * t * t,
      y: from.y * (1 - t) ** 2 + 2 * control.y * t * (1 - t) + to.y * t * t,
    }),
  };
}

/** A relationship from a node to itself, looped over its top. */
export function loopEdge(top: Point, arrow: number): EdgeShape {
  return {
    path: `M${top.x - 6},${top.y} C${top.x - 34},${top.y - 44} ${top.x + 34},${top.y - 44} ${top.x + 6},${top.y - arrow}`,
    tip: { x: top.x + 6, y: top.y, angle: 100 },
    labelAt: () => ({ x: top.x, y: top.y - 34 }),
  };
}

/**
 * From one card's side to the facing side of another, through any points on
 * the way. A relationship that runs back up the layers leaves to the left.
 */
export function layerEdge(
  from: Point,
  to: Point,
  via: Point[],
  arrow: number,
): EdgeShape {
  const back = to.x < from.x;
  const end = { x: to.x + (back ? arrow : -arrow), y: to.y };
  const stops = [from, ...via, end];
  const path = stops.slice(1).reduce((d, stop, i) => {
    const previous = stops[i];
    const reach = (stop.x - previous.x) / 2;
    return `${d} C${previous.x + reach},${previous.y} ${stop.x - reach},${stop.y} ${stop.x},${stop.y}`;
  }, `M${from.x},${from.y}`);
  return {
    path,
    tip: { ...to, angle: back ? 180 : 0 },
    labelAt: (t) =>
      via.length > 0
        ? via[Math.floor(via.length / 2)]
        : {
            x: from.x + (end.x - from.x) * (1.5 * t * (1 - t) + t ** 3),
            y: from.y + (end.y - from.y) * (3 * t * t * (1 - t) + t ** 3),
          },
  };
}

/**
 * From one star's rim to another's along a branch, bending smoothly past each
 * point of `route`.
 */
export function branchEdge(
  from: Point,
  to: Point,
  fromRadius: number,
  toRadius: number,
  route: Point[],
  arrow: number,
): EdgeShape {
  // A point within reach of either star would turn the line, and its arrow,
  // back on itself.
  const within = (p: Point, centre: Point, reach: number) =>
    Math.hypot(p.x - centre.x, p.y - centre.y) <= reach;
  let first = 0;
  let beyond = route.length;
  while (first < beyond && within(route[first], from, fromRadius + 4)) first++;
  while (
    beyond > first &&
    within(route[beyond - 1], to, toRadius + arrow + 4)
  ) {
    beyond--;
  }
  const via = route.slice(first, beyond);
  if (via.length === 0) {
    return starEdge(from, to, fromRadius, toRadius, 0, arrow);
  }
  const rim = (centre: Point, towards: Point, radius: number) => {
    const dx = towards.x - centre.x;
    const dy = towards.y - centre.y;
    const d = Math.max(Math.hypot(dx, dy), 1);
    return { x: centre.x + (dx / d) * radius, y: centre.y + (dy / d) * radius };
  };
  const last = via[via.length - 1];
  const start = rim(from, via[0], fromRadius + 2);
  const tip = rim(to, last, toRadius + 2);
  const end = rim(to, last, toRadius + 2 + arrow);
  const middle = (a: Point, b: Point) => ({
    x: (a.x + b.x) / 2,
    y: (a.y + b.y) / 2,
  });
  const path = via.reduce((d, point, i) => {
    const next = i === via.length - 1 ? end : middle(point, via[i + 1]);
    return `${d} Q${point.x},${point.y} ${next.x},${next.y}`;
  }, `M${start.x},${start.y}`);
  const stops = [start, ...via, end];
  return {
    path,
    tip: { ...tip, angle: degrees(tip.x - end.x, tip.y - end.y) },
    labelAt: (t) => {
      const at = t * (stops.length - 1);
      const i = Math.min(Math.floor(at), stops.length - 2);
      const [a, b] = [stops[i], stops[i + 1]];
      return {
        x: a.x + (b.x - a.x) * (at - i),
        y: a.y + (b.y - a.y) * (at - i),
      };
    },
  };
}

/** `via`, worked out between two points, carried along when those move. */
export function carried(
  route: { from: Point; to: Point; via: Point[] },
  from: Point,
  to: Point,
): Point[] {
  const ux = route.to.x - route.from.x;
  const uy = route.to.y - route.from.y;
  const vx = to.x - from.x;
  const vy = to.y - from.y;
  const size = ux * ux + uy * uy || 1;
  const cos = (vx * ux + vy * uy) / size;
  const sin = (vy * ux - vx * uy) / size;
  return route.via.map((p) => {
    const x = p.x - route.from.x;
    const y = p.y - route.from.y;
    return { x: from.x + x * cos - y * sin, y: from.y + x * sin + y * cos };
  });
}

/**
 * From the bottom of one card to the top of one below. Where rows are in the
 * way it runs down beside them, at `aside`.
 */
export function downEdge(
  from: Point,
  to: Point,
  aside: number | null,
  arrow: number,
): EdgeShape {
  const end = { x: to.x, y: to.y - arrow };
  const lead = 9;
  let path: string;
  if (aside === null) {
    const reach = (end.y - from.y) / 2;
    path = `M${from.x},${from.y} C${from.x},${from.y + reach} ${end.x},${end.y - reach} ${end.x},${end.y}`;
  } else {
    const out = from.y + lead;
    const back = to.y - lead - arrow / 2;
    const run = Math.sign(aside - from.x) || 1;
    const home = Math.sign(end.x - aside) || 1;
    const fall = Math.sign(back - out) || 1;
    const bend = Math.min(8, Math.abs(back - out) / 2);
    path =
      `M${from.x},${from.y} Q${from.x},${out} ${from.x + run * lead},${out}` +
      ` H${aside - run * bend} Q${aside},${out} ${aside},${out + fall * bend}` +
      ` V${back - fall * bend} Q${aside},${back} ${aside + home * bend},${back}` +
      ` H${end.x - home * 5} Q${end.x},${back} ${end.x},${end.y}`;
  }
  return {
    path,
    tip: { ...to, angle: 90 },
    labelAt: () => ({ x: to.x, y: to.y - 23 }),
  };
}
