import { groupBy, type Point } from './graphLayout';

/** Fewest neighbours whose lines are worth gathering into branches. */
const BRANCH_MIN = 12;
/**
 * Most neighbours whose lines are gathered. Every join looks at each branch
 * left, so the work grows with the square of this; past it, and past where
 * branches can still be told apart, lines run straight.
 */
export const BRANCH_MAX = 600;
/** How sharply two branches may turn towards each other: cot of 25 degrees. */
const TURN = 2.14;
/** Widest angle two branches meet across. */
const MAX_SPREAD = Math.PI / 3;
/** Where a branch meets one further in, as a share of the nearer's distance. */
const PAST = 0.86;
/** Space between a hub's rim and where its trunks begin. */
const TRUNK = 26;
/** Space a line leaves around a star it passes. */
const CLEAR = 9;

interface Branch {
  r: number;
  angle: number;
  /** Leaves beyond this point, with the way to each from here outwards. */
  leaves: Array<{ id: string; way: Point[] }>;
  /** The star here, if this is one rather than a meeting point. */
  radius: number;
}

/** The turn from `a` to `b`, anticlockwise, from 0 to a full circle. */
const turn = (a: number, b: number) =>
  (((b - a) % (2 * Math.PI)) + 2 * Math.PI) % (2 * Math.PI);

/** Where two neighbouring branches meet on the way in to their hub. */
function meeting(a: Branch, b: Branch) {
  const spread = turn(a.angle, b.angle);
  const r = Math.min(
    Math.sqrt(a.r * b.r) * Math.exp((-spread * TURN) / 2),
    PAST * Math.min(a.r, b.r),
  );
  const pullA = Math.log(a.r / r);
  const pullB = Math.log(b.r / r);
  return { r, angle: a.angle + (spread * pullA) / (pullA + pullB), spread };
}

/**
 * The ways out from one hub to its leaves, as branches: neighbouring lines join
 * on the way in, furthest first, so they share trunks and never cross.
 */
function branchesOf(
  hub: Point,
  hubRadius: number,
  leaves: Array<{ id: string; at: Point; radius: number }>,
): Map<string, Point[]> {
  const place = (r: number, angle: number): Point => ({
    x: hub.x + r * Math.cos(angle),
    y: hub.y + r * Math.sin(angle),
  });
  const ring: Branch[] = leaves
    .map(({ id, at, radius }) => ({
      r: Math.max(Math.hypot(at.x - hub.x, at.y - hub.y), 1),
      angle: Math.atan2(at.y - hub.y, at.x - hub.x),
      leaves: [{ id, way: [] }],
      radius,
    }))
    .sort((a, b) => a.angle - b.angle);

  // Where each branch meets the next one round. A join changes two of these.
  const meetings = ring.map((b, i) => meeting(b, ring[(i + 1) % ring.length]));
  while (ring.length > 1) {
    let best = -1;
    let at = { r: hubRadius + TRUNK, angle: 0, spread: 0 };
    meetings.forEach((next, i) => {
      if (next.spread < MAX_SPREAD && next.r > at.r) {
        best = i;
        at = next;
      }
    });
    if (best < 0) break;
    const a = ring[best];
    const b = ring[(best + 1) % ring.length];
    const point = place(at.r, at.angle);
    // The one from further out keeps clear of the star it passes.
    const inner = a.r < b.r ? a : b;
    const past =
      inner.radius > 0
        ? Math.max(
            at.spread,
            Math.asin(Math.min(1, (inner.radius + CLEAR) / inner.r)),
          ) * (inner === a ? 1 : -1)
        : 0;
    const aside = past ? place(inner.r, inner.angle + past) : null;
    const extend = (branch: Branch) =>
      branch.leaves.map(({ id, way }) => ({
        id,
        way: [
          point,
          ...(aside && branch !== inner ? [aside] : []),
          ...(branch.radius > 0 ? [] : [place(branch.r, branch.angle)]),
          ...way.slice(branch.radius > 0 ? 0 : 1),
        ],
      }));
    ring[best] = {
      r: at.r,
      angle: at.angle,
      leaves: [...extend(a), ...extend(b)],
      radius: 0,
    };
    const gone = (best + 1) % ring.length;
    ring.splice(gone, 1);
    meetings.splice(gone, 1);
    const joined = gone < best ? best - 1 : best;
    for (const i of [(joined + ring.length - 1) % ring.length, joined]) {
      meetings[i] = meeting(ring[i], ring[(i + 1) % ring.length]);
    }
  }
  return new Map(
    ring.flatMap((b) => b.leaves.map(({ id, way }) => [id, way] as const)),
  );
}

/**
 * The points each relationship passes through, by its id, from source to
 * target. A hub's many lines gather into branches instead of each running
 * straight. Relationships that share their two nodes with another, or join no
 * hub or one with too many, are left out and run straight.
 */
export function branchRoutes(
  centres: Map<string, Point>,
  diameters: Map<string, number>,
  links: Array<{ id: string; source: string; target: string }>,
): Map<string, Point[]> {
  const pairOf = (a: string, b: string) => JSON.stringify([a, b].sort());
  const perPair = new Map<string, number>();
  const neighbours = new Map<string, Set<string>>();
  for (const { source, target } of links) {
    const pair = pairOf(source, target);
    perPair.set(pair, (perPair.get(pair) ?? 0) + 1);
    if (source === target) continue;
    for (const [from, to] of [
      [source, target],
      [target, source],
    ]) {
      const set = neighbours.get(from) ?? new Set();
      neighbours.set(from, set.add(to));
    }
  }
  const degree = (id: string) => neighbours.get(id)?.size ?? 0;
  const radius = (id: string) => (diameters.get(id) ?? 0) / 2;

  const own: Array<{ hub: string; id: string; leaf: string }> = [];
  const outward = new Map<string, boolean>();
  for (const { id, source, target } of links) {
    if (source === target || perPair.get(pairOf(source, target)) !== 1)
      continue;
    const out = degree(source) >= degree(target);
    const [hub, leaf] = out ? [source, target] : [target, source];
    if (degree(hub) < BRANCH_MIN || degree(hub) > BRANCH_MAX) continue;
    outward.set(id, out);
    own.push({ hub, id, leaf });
  }

  const routes = new Map<string, Point[]>();
  groupBy(own, ({ hub }) => hub).forEach((spokes, hub) => {
    const leaves = spokes.map(({ id, leaf }) => ({
      id,
      at: centres.get(leaf)!,
      radius: radius(leaf),
    }));
    branchesOf(centres.get(hub)!, radius(hub), leaves).forEach((way, id) => {
      if (way.length > 0) {
        routes.set(id, outward.get(id) ? way : [...way].reverse());
      }
    });
  });
  return routes;
}
