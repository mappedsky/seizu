import { branchRoutes } from './graphBranches';
import { dotDiameter, nodeDegrees } from './graphLabels';
import {
  type DownRoute,
  type DrawnLink,
  type GraphLayout,
  layCards,
  layCardsDown,
  mayLayer,
  type Point,
  preferredLayout,
  type Size,
  starLayout,
} from './graphLayout';

/** Diameter of a stack among the stars: room for its count. */
const STACK_DIAMETER = 44;

/** What is to be drawn and the space for it: all that a layout depends on. */
export interface ArrangeRequest {
  cards: Array<{ id: string; name: string; group: string; members: number }>;
  links: Array<Omit<DrawnLink, 'original'>>;
  /** The layout asked for, or null for the one the graph suits. */
  layout: GraphLayout | null;
  /** Whether relationships show their names, which takes room. */
  labelled: boolean;
  /** Layers run down the page. */
  phone: boolean;
  /** Tallest chart of layers to open unasked. */
  maxHeight: number;
}

/** Where everything goes, by id. */
export interface Arrangement {
  layout: GraphLayout;
  centres: Map<string, Point>;
  degrees: Map<string, number>;
  diameters: Map<string, number>;
  /** Of each card, in layers. */
  sizes: Map<string, Size> | null;
  /** Points a relationship passes through, for those that do not run straight. */
  routes: Map<string, Point[]> | null;
  down: Map<string, DownRoute> | null;
}

/**
 * Works out a chart. Slow for more than a few dozen nodes, so call it through
 * `useArrangement`, which keeps that off the page's thread.
 */
export function arrange({
  cards,
  links,
  layout,
  labelled,
  phone,
  maxHeight,
}: ArrangeRequest): Arrangement {
  const degrees = nodeDegrees(
    links.map(({ source, target }) => ({ source, target })),
  );
  const diameters = new Map(
    cards.map((c) => [
      c.id,
      c.members > 0 ? STACK_DIAMETER : dotDiameter(degrees.get(c.id) ?? 0),
    ]),
  );
  if (
    layout === 'layers' ||
    (layout === null && mayLayer(cards.length, links.length))
  ) {
    const layered = phone
      ? layCardsDown(cards, links)
      : { ...layCards(cards, links, labelled), down: null };
    if (layout || preferredLayout(layered, maxHeight) === 'layers') {
      const { centres, sizes, routes, down } = layered;
      return {
        layout: 'layers',
        centres,
        degrees,
        diameters,
        sizes,
        routes,
        down,
      };
    }
  }
  const centres = starLayout(diameters, links);
  return {
    layout: 'stars',
    centres,
    degrees,
    diameters,
    sizes: null,
    routes: labelled ? null : branchRoutes(centres, diameters, links),
    down: null,
  };
}

/** Whether a chart is small enough to work out without the page noticing. */
export function isQuick({ cards, links }: ArrangeRequest): boolean {
  return cards.length <= 30 && links.length <= 60;
}
