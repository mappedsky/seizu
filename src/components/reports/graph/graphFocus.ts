import type { Edge, Node } from '@xyflow/react';

const DIM_OPACITY = 0.35;
const FULL_OPACITY = 1;
/** Most nodes and relationships to fade; more at once stalls the page. */
const FADE_MAX = 250;
const fade = (nodes: Node[], edges: Edge[]) =>
  nodes.length + edges.length > FADE_MAX ? 'none' : 'opacity 0.2s';
const MATCHED = 'matched';
const UNMATCHED = 'unmatched';
/** Lit nodes draw above the relationship plates that may cross them. */
const NAME_Z = 1002;
/** Most relationships a focused node labels on plates; a hub labels none. */
export const FOCUS_LABEL_LIMIT = 12;

export function applyFocusOpacity(
  nodes: Node[],
  edges: Edge[],
  focusedId: string | null,
  edgeColor: string,
): { nodes: Node[]; edges: Edge[] } {
  const transition = fade(nodes, edges);

  if (focusedId === null) {
    return {
      nodes: nodes.map((n) => ({
        ...n,
        zIndex: 0,
        data: { ...n.data, focused: false },
        style: { ...n.style, opacity: FULL_OPACITY, transition },
      })),
      edges: edges.map((e) => ({
        ...e,
        data: { ...e.data, labelMuted: false, focused: false },
        style: {
          ...e.style,
          stroke: edgeColor,
          opacity: FULL_OPACITY,
          transition,
        },
        labelStyle: { ...e.labelStyle, opacity: FULL_OPACITY },
        labelBgStyle: { ...e.labelBgStyle, opacity: FULL_OPACITY },
      })),
    };
  }

  const isNode = nodes.some((n) => n.id === focusedId);

  if (isNode) {
    const connectedEdgeIds = new Set<string>();
    const neighborNodeIds = new Set<string>([focusedId]);
    for (const e of edges) {
      if (e.source === focusedId || e.target === focusedId) {
        connectedEdgeIds.add(e.id);
        neighborNodeIds.add(e.source === focusedId ? e.target : e.source);
      }
    }
    // A hub's relationships would stack their labels over each other; it
    // keeps only those already drawn, and the legend names the rest.
    const quietFocus = connectedEdgeIds.size > FOCUS_LABEL_LIMIT;
    return {
      nodes: nodes.map((n) => ({
        ...n,
        zIndex: neighborNodeIds.has(n.id) ? NAME_Z : 0,
        data: { ...n.data, focused: neighborNodeIds.has(n.id) },
        style: {
          ...n.style,
          opacity: neighborNodeIds.has(n.id) ? FULL_OPACITY : DIM_OPACITY,
          transition,
        },
      })),
      edges: edges.map((e) => ({
        ...e,
        data: {
          ...e.data,
          labelMuted: quietFocus && Boolean(e.data?.['labelHidden']),
          focused: connectedEdgeIds.has(e.id),
        },
        style: {
          ...e.style,
          stroke: edgeColor,
          opacity: connectedEdgeIds.has(e.id) ? FULL_OPACITY : DIM_OPACITY,
          transition,
        },
        labelStyle: {
          ...e.labelStyle,
          opacity: connectedEdgeIds.has(e.id) ? FULL_OPACITY : DIM_OPACITY,
        },
        labelBgStyle: {
          ...e.labelBgStyle,
          opacity: connectedEdgeIds.has(e.id) ? FULL_OPACITY : DIM_OPACITY,
        },
      })),
    };
  }

  // Edge focused
  const focusedEdge = edges.find((e) => e.id === focusedId);
  if (!focusedEdge) return { nodes, edges };
  const litNodeIds = new Set([focusedEdge.source, focusedEdge.target]);
  return {
    nodes: nodes.map((n) => ({
      ...n,
      zIndex: litNodeIds.has(n.id) ? NAME_Z : 0,
      data: { ...n.data, focused: litNodeIds.has(n.id) },
      style: {
        ...n.style,
        opacity: litNodeIds.has(n.id) ? FULL_OPACITY : DIM_OPACITY,
        transition,
      },
    })),
    edges: edges.map((e) => ({
      ...e,
      data: { ...e.data, labelMuted: false, focused: e.id === focusedId },
      style: {
        ...e.style,
        stroke: edgeColor,
        opacity: e.id === focusedId ? FULL_OPACITY : DIM_OPACITY,
        transition,
      },
      labelStyle: {
        ...e.labelStyle,
        opacity: e.id === focusedId ? FULL_OPACITY : DIM_OPACITY,
      },
      labelBgStyle: {
        ...e.labelBgStyle,
        opacity: e.id === focusedId ? FULL_OPACITY : DIM_OPACITY,
      },
    })),
  };
}

/**
 * Light one group: its nodes and the relationships between them stay at full
 * strength and show their names; everything else dims. A null group clears.
 */
export function applyGroupFocus(
  nodes: Node[],
  edges: Edge[],
  group: string | null,
  edgeColor: string,
): { nodes: Node[]; edges: Edge[] } {
  if (group === null) return applyFocusOpacity(nodes, edges, null, edgeColor);
  const transition = fade(nodes, edges);
  const inGroup = new Set(
    nodes.filter((n) => n.data?.['group'] === group).map((n) => n.id),
  );
  const lit = (e: Edge) => inGroup.has(e.source) && inGroup.has(e.target);
  return {
    nodes: nodes.map((n) => ({
      ...n,
      zIndex: inGroup.has(n.id) ? NAME_Z : 0,
      data: { ...n.data, focused: inGroup.has(n.id) },
      style: {
        ...n.style,
        opacity: inGroup.has(n.id) ? FULL_OPACITY : DIM_OPACITY,
        transition,
      },
    })),
    edges: edges.map((e) => ({
      ...e,
      data: { ...e.data, labelMuted: false, focused: lit(e) },
      style: {
        ...e.style,
        stroke: edgeColor,
        opacity: lit(e) ? FULL_OPACITY : DIM_OPACITY,
        transition,
      },
      labelStyle: {
        ...e.labelStyle,
        opacity: lit(e) ? FULL_OPACITY : DIM_OPACITY,
      },
    })),
  };
}

/**
 * Light one relationship type: its relationships and the nodes they join stay
 * at full strength, and the nodes show their names; everything else dims. The
 * relationships keep their labels quiet, since the legend already names them.
 */
export function applyTypeFocus(
  nodes: Node[],
  edges: Edge[],
  type: string | null,
  edgeColor: string,
): { nodes: Node[]; edges: Edge[] } {
  if (type === null) return applyFocusOpacity(nodes, edges, null, edgeColor);
  const transition = fade(nodes, edges);
  const lit = (e: Edge) => e.data?.['relType'] === type;
  const ends = new Set(edges.filter(lit).flatMap((e) => [e.source, e.target]));
  return {
    nodes: nodes.map((n) => ({
      ...n,
      zIndex: ends.has(n.id) ? NAME_Z : 0,
      data: { ...n.data, focused: ends.has(n.id) },
      style: {
        ...n.style,
        opacity: ends.has(n.id) ? FULL_OPACITY : DIM_OPACITY,
        transition,
      },
    })),
    edges: edges.map((e) => ({
      ...e,
      data: { ...e.data, labelMuted: true, focused: lit(e) },
      style: {
        ...e.style,
        stroke: edgeColor,
        opacity: lit(e) ? FULL_OPACITY : DIM_OPACITY,
        transition,
      },
      labelStyle: {
        ...e.labelStyle,
        opacity: lit(e) ? FULL_OPACITY : DIM_OPACITY,
      },
    })),
  };
}

/** Light a set of nodes, such as search matches, and what joins them. */
export function applySetFocus(
  nodes: Node[],
  edges: Edge[],
  ids: ReadonlySet<string>,
  edgeColor: string,
): { nodes: Node[]; edges: Edge[] } {
  const tagged = nodes.map((n) => ({
    ...n,
    data: { ...n.data, group: ids.has(n.id) ? MATCHED : UNMATCHED },
  }));
  const lit = applyGroupFocus(tagged, edges, MATCHED, edgeColor);
  return {
    nodes: lit.nodes.map((n, i) => ({
      ...n,
      data: { ...n.data, group: nodes[i].data['group'] },
    })),
    edges: lit.edges,
  };
}
