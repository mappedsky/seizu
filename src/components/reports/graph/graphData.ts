import { chartPalette } from 'src/theme/brand';
import {
  nonSeverityPalette,
  severityColor,
  severityOf,
} from 'src/theme/severity';

export interface GraphNode {
  id: string | number;
  neo4j_id?: string | number;
  labels?: string[];
  properties?: Record<string, unknown>;
  label?: string;
  group?: string;
  [key: string]: unknown;
}

export interface GraphLink {
  id?: string | number;
  neo4j_id?: string | number;
  source: string | number | GraphNode;
  target: string | number | GraphNode;
  type?: string;
  properties?: Record<string, unknown>;
  [key: string]: unknown;
}

export interface GraphData {
  nodes: GraphNode[];
  links: GraphLink[];
}

export function normalizeGraphData(value: unknown): GraphData | null {
  if (typeof value !== 'object' || value === null) return null;
  const graph = value as Record<string, unknown>;
  if (!Array.isArray(graph['nodes']) || !Array.isArray(graph['links']))
    return null;
  return {
    nodes: graph['nodes'] as GraphNode[],
    links: graph['links'] as GraphLink[],
  };
}

// ─── Neo4j path format ────────────────────────────────────────────────────────

interface Neo4jPathNode {
  id: string | number;
  labels: string[];
  properties: Record<string, unknown>;
}

interface Neo4jPathRelationship {
  id: string | number;
  type: string;
  start_node_id: string | number;
  end_node_id: string | number;
  properties: Record<string, unknown>;
}

interface Neo4jPathValue {
  nodes: Neo4jPathNode[];
  relationships: Neo4jPathRelationship[];
}

function isPathValue(v: unknown): v is Neo4jPathValue {
  if (typeof v !== 'object' || v === null) return false;
  const obj = v as Record<string, unknown>;
  return Array.isArray(obj['nodes']) && Array.isArray(obj['relationships']);
}

export function readGraphValue(
  item: GraphNode | GraphLink,
  key: string,
): unknown {
  const properties = item.properties;
  if (
    key !== 'group' &&
    properties &&
    Object.prototype.hasOwnProperty.call(properties, key)
  ) {
    return properties[key];
  }
  if (Object.prototype.hasOwnProperty.call(item, key)) {
    return item[key];
  }
  return properties?.[key];
}

function graphNodeId(node: Neo4jPathNode): string | number {
  const propertyId = node.properties['id'];
  if (typeof propertyId === 'string' && propertyId.length > 0)
    return propertyId;
  if (typeof propertyId === 'number') return propertyId;
  return node.id;
}

export function graphNodeHoverId(
  node: Pick<GraphNode, 'id' | 'neo4j_id' | 'properties'>,
): string {
  const propertyId = node.properties?.['id'];
  if (typeof propertyId === 'string' && propertyId.length > 0)
    return propertyId;
  if (typeof propertyId === 'number') return String(propertyId);
  if (node.neo4j_id !== undefined) return String(node.neo4j_id);
  return String(node.id);
}

/**
 * Given query records, extract a GraphData object.
 *
 * Tries two formats in order:
 *  1. Explicit graph key: first record has a `graph` key with `{nodes, links}` arrays.
 *  2. Path format: any value in any record that has `{nodes, relationships}` — the
 *     backend serialises Neo4j Path objects this way when the query does `RETURN path`.
 *     Nodes are de-duplicated by id across all records.
 */
export function extractGraphData(
  records: Record<string, unknown>[],
  nodeLabelKey: string,
): GraphData | null {
  if (records.length === 0) return null;

  // ── Format 1: explicit graph map (any key whose value has {nodes, links}) ─
  for (const value of Object.values(records[0])) {
    const graph = normalizeGraphData(value);
    if (graph) return graph;
  }

  // ── Format 2: path values across all records ──────────────────────────────
  const nodeMap = new Map<string | number, GraphNode>();
  const nodeIdByNeo4jId = new Map<string | number, string | number>();
  const links: GraphLink[] = [];
  // Paths returned together usually share relationships (every path from one
  // repository starts on the same edge). Each relationship is one link: a
  // repeat would draw a stacked edge and add another spring to the layout.
  const seenRelationships = new Set<string | number>();
  let foundPaths = false;

  for (const record of records) {
    for (const value of Object.values(record)) {
      if (!isPathValue(value)) continue;
      foundPaths = true;
      for (const n of value.nodes) {
        const id = graphNodeId(n);
        nodeIdByNeo4jId.set(n.id, id);
        if (!nodeMap.has(id)) {
          nodeMap.set(id, {
            id,
            neo4j_id: n.id,
            label: String(
              n.properties[nodeLabelKey] ?? n.properties['name'] ?? id,
            ),
            group: n.labels[0] ?? 'default',
            labels: n.labels,
            properties: n.properties,
          });
        }
      }
      for (const rel of value.relationships) {
        if (seenRelationships.has(rel.id)) continue;
        seenRelationships.add(rel.id);
        links.push({
          neo4j_id: rel.id,
          source: nodeIdByNeo4jId.get(rel.start_node_id) ?? rel.start_node_id,
          target: nodeIdByNeo4jId.get(rel.end_node_id) ?? rel.end_node_id,
          type: rel.type,
          properties: rel.properties,
        });
      }
    }
  }

  if (foundPaths) {
    return { nodes: [...nodeMap.values()], links };
  }

  return null;
}

/** The ids of the nodes a link joins, whichever form its ends arrived in. */
export function linkEnds(link: GraphLink): [string, string] {
  const id = (end: GraphLink['source']) =>
    String(typeof end === 'object' ? end.id : end);
  return [id(link.source), id(link.target)];
}

// ─── Colours ─────────────────────────────────────────────────────────────────

// Group → stable index. Color is resolved against a palette at call time so
// the same group keeps its slot across renders while still swapping between
// the light/dark brand palettes when the theme mode changes.
const GROUP_INDEX_MAP = new Map<string, number>();

export function colorForGroup(
  group: string,
  palette: readonly string[] = chartPalette.dark,
): string {
  let index = GROUP_INDEX_MAP.get(group);
  if (index === undefined) {
    index = GROUP_INDEX_MAP.size;
    GROUP_INDEX_MAP.set(group, index);
  }
  return palette[index % palette.length];
}

/**
 * A node's fill: a severity group takes that level's fixed color, so CRITICAL
 * reads the same here as in every other panel; any other group takes the next
 * palette slot, from the hues severity leaves free when the graph has any.
 */
export function nodeColor(
  group: unknown,
  palette: readonly string[],
  mode: 'light' | 'dark',
  severityGraph = false,
): string {
  const severity = severityOf(group);
  if (severity) return severityColor(severity, mode);
  return colorForGroup(
    String(group ?? 'default'),
    severityGraph ? nonSeverityPalette(mode) : palette,
  );
}
