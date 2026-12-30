import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  Box,
  Button,
  CircularProgress,
  Divider,
  IconButton,
  InputAdornment,
  TextField,
  ToggleButton,
  ToggleButtonGroup,
  Tooltip,
  Typography,
  useMediaQuery,
} from '@mui/material';
import { useTheme } from '@mui/material/styles';
import Add from '@mui/icons-material/Add';
import CenterFocusStrong from '@mui/icons-material/CenterFocusStrong';
import Close from '@mui/icons-material/Close';
import Remove from '@mui/icons-material/Remove';
import UnfoldMore from '@mui/icons-material/UnfoldMore';
import Search from '@mui/icons-material/Search';
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  type Edge,
  EdgeLabelRenderer,
  type EdgeProps,
  Handle,
  MiniMap,
  type Node,
  type NodeProps,
  Panel,
  Position,
  ReactFlow,
  ReactFlowProvider,
  type ReactFlowState,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
  useStore,
  useStoreApi,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import GraphDetailPanel from 'src/components/reports/GraphDetailPanel';
import { chartColorsFor } from 'src/theme/brand';
import { severityOf } from 'src/theme/severity';
import GraphConnections, { type ConnectionGroup } from './GraphConnections';
import {
  GraphLegend,
  type LegendFocus,
  type LegendGroup,
  NARROW_PANEL,
} from './GraphLegend';
import {
  type GraphData,
  type GraphLink,
  type GraphNode,
  graphNodeHoverId,
  linkEnds,
  nodeColor,
  readGraphValue,
} from './graphData';
import {
  type EdgeShape,
  layerEdge,
  loopEdge,
  parallelBend,
  starEdge,
  branchEdge,
  carried,
  downEdge,
} from './graphEdgePath';
import GraphDetailSheet, {
  SHEET_PEEK,
  type SheetStop,
} from './GraphDetailSheet';
import {
  applyFocusOpacity,
  applyGroupFocus,
  applySetFocus,
  applyTypeFocus,
  FOCUS_LABEL_LIMIT,
} from './graphFocus';
import {
  DOT_MIN,
  EDGE_ARROW_LENGTH,
  LABEL_CHAR_WIDTH,
  lightNodeLabels,
  type LabelSide,
  NODE_LABEL_FONT_SIZE,
  NODE_LABEL_GAP,
  placeEdgeLabels,
  placeNodeLabels,
  RELATIONSHIP_LABEL_FONT_SIZE,
  RELATIONSHIP_LABEL_OFFSET,
  relationshipLabelTransform,
  relationshipTypes,
  shortNodeLabel,
} from './graphLabels';
import {
  type DrawnLink,
  foldedNeighbours,
  foldGraph,
  type FoldedGraph,
  type Folding,
  type GraphLayout,
  type GraphStack,
  groupBy,
  LAYER_GAP,
  type DownRoute,
  NO_FOLDING,
  type Point,
  type Size,
  withFold,
  withOpened,
} from './graphLayout';
import { useArrangement } from './useArrangement';

/** Relationship types are mostly capitals, wider than a name's letters. */
const CAPITAL_WIDTH = 7.5;
/** Above this many relationships, their names wait for focus. */
const EDGE_LABEL_LIMIT = 24;
/** Fewest nodes worth a search field. */
const SEARCH_MIN_NODES = 10;
/** Fewest drawn nodes worth an overview map. */
const MAP_MIN_NODES = 30;
const MAP_HEIGHT = 84;
const MAP_WIDTH = 132;
/** The furthest a selection zooms out to take in a node's neighbours. */
const NEAR_MIN_ZOOM = 0.6;
const MOVE_MS = 240;
const EASE_OUT = 'cubic-bezier(0.16, 1, 0.3, 1)';
const DETAIL_WIDTH = 300;
/**
 * Most to draw unasked, in nodes, with a relationship as half of one. The page
 * does nothing else while it draws, however quickly the layout is worked out.
 */
const DRAW_BUDGET = 750;
/** Most to draw even when the reader asks for it. */
const DRAW_MAX_NODES = 1500;
const DRAW_MAX_LINKS = 3000;
/** Most nodes and relationships to fold, which the page also waits for. */
const FOLD_MAX = 10_000;
/**
 * Set on the flow's root: what a name is scaled by to hold its size on screen
 * while the chart is zoomed out.
 */
const LABEL_SCALE = '--graph-label-scale';

/** What is open in a graph; the panel keeps it while another tab is shown. */
export interface GraphView {
  /** The layout asked for, or null for the one the graph suits. */
  layout: GraphLayout | null;
  selected: { kind: 'node' | 'link'; id: string } | null;
  folding: Folding;
  /**
   * The large graph the reader chose to wait for. Results that replace it may be
   * larger still, so they are asked about again.
   */
  drawAnyway: GraphData | null;
}

export const INITIAL_VIEW: GraphView = {
  layout: null,
  selected: null,
  folding: NO_FOLDING,
  drawAnyway: null,
};

// ─── Nodes ───────────────────────────────────────────────────────────────────

const hiddenHandle: React.CSSProperties = {
  background: 'transparent',
  border: 0,
  height: 1,
  minHeight: 1,
  minWidth: 1,
  opacity: 0,
  pointerEvents: 'none',
  width: 1,
};
const centreHandle: React.CSSProperties = {
  ...hiddenHandle,
  left: '50%',
  right: 'auto',
  top: '50%',
  transform: 'translate(-50%, -50%)',
};

/** Screen pixels between a selected star's rim and its orbit. */
const ORBIT_GAP = 3;
/** `px` screen pixels, in the chart's own units at the current zoom. */
const onScreen = (px: number) => `calc(${px}px * var(${LABEL_SCALE}, 1))`;

/**
 * The selected star's orbit, from the Seizu mark: a ring and its four ticks.
 * It hugs the star by the same few pixels at any zoom, inside the room a name
 * leaves, so it never reaches a neighbour's dot or name.
 */
function Orbit({ color }: { color: string }) {
  const middle = { left: '50%', top: '50%' } as const;
  return (
    <Box
      aria-hidden
      sx={{
        border: `${onScreen(1.5)} solid ${color}`,
        borderRadius: '50%',
        inset: onScreen(-ORBIT_GAP - 1.5),
        pointerEvents: 'none',
        position: 'absolute',
        '@media (prefers-reduced-motion: no-preference)': {
          animation: `graph-orbit ${MOVE_MS}ms ${EASE_OUT}`,
        },
        '@keyframes graph-orbit': {
          from: { opacity: 0, transform: 'scale(1.25) rotate(-45deg)' },
        },
      }}
    >
      {(['top', 'right', 'bottom', 'left'] as const).map((side) => {
        const upright = side === 'top' || side === 'bottom';
        return (
          <Box
            key={side}
            component="span"
            sx={{
              ...middle,
              bgcolor: color,
              height: onScreen(upright ? 3 : 1.5),
              position: 'absolute',
              transform: 'translate(-50%, -50%)',
              width: onScreen(upright ? 1.5 : 3),
              ...(side === 'top' && { top: onScreen(-1) }),
              ...(side === 'bottom' && { top: `calc(100% + ${onScreen(1)})` }),
              ...(side === 'left' && { left: onScreen(-1) }),
              ...(side === 'right' && { left: `calc(100% + ${onScreen(1)})` }),
            }}
          />
        );
      })}
    </Box>
  );
}

const LABEL_AT: Record<
  LabelSide,
  { at: React.CSSProperties; shift: string; origin: string }
> = {
  right: {
    at: { left: '100%', top: '50%' },
    shift: `translate(${NODE_LABEL_GAP}px, -50%)`,
    origin: '0 0',
  },
  left: {
    at: { right: '100%', top: '50%' },
    shift: `translate(${-NODE_LABEL_GAP}px, -50%)`,
    origin: '100% 0',
  },
  below: {
    at: { left: '50%', top: '100%' },
    shift: 'translate(-50%, 4px)',
    origin: '0 0',
  },
  above: {
    at: { bottom: '100%', left: '50%' },
    shift: 'translate(-50%, -4px)',
    origin: '0 100%',
  },
};

function StarNode({ data }: NodeProps) {
  const theme = useTheme();
  const [hovered, setHovered] = useState(false);
  const color = String(data['color']);
  const diameter = Number(data['diameter']);
  const name = String(data['label']);
  const selected = Boolean(data['selected']);
  const members = Number(data['members'] ?? 0);
  const side = (data['labelSide'] as LabelSide | null) ?? null;
  const canvas = theme.palette.background.default;
  const { at, shift, origin } = LABEL_AT[side ?? 'right'];

  return (
    <Tooltip
      title={String(data['hint'])}
      arrow
      disableInteractive
      enterDelay={150}
      enterNextDelay={0}
      placement="top"
    >
      <div
        style={{ cursor: 'pointer', height: diameter, width: diameter }}
        onMouseEnter={() => setHovered(true)}
        onMouseLeave={() => setHovered(false)}
      >
        <Handle type="target" position={Position.Left} style={centreHandle} />
        <Handle type="source" position={Position.Right} style={centreHandle} />
        {members > 0 ? (
          // A stack is a cluster: a second rim behind the first.
          <div
            style={{
              border: `1.5px solid ${color}`,
              borderRadius: '50%',
              inset: -5,
              position: 'absolute',
            }}
          />
        ) : null}
        {selected ? <Orbit color={theme.palette.primary.main} /> : null}
        <div
          style={{
            alignItems: 'center',
            background: color,
            borderRadius: '50%',
            color: theme.palette.getContrastText(color),
            display: 'flex',
            fontSize: 14,
            fontVariantNumeric: 'tabular-nums',
            fontWeight: 700,
            height: '100%',
            justifyContent: 'center',
          }}
        >
          {members > 0 ? members : null}
        </div>
        {side !== null || hovered || selected ? (
          <span
            style={{
              ...at,
              color: theme.palette.text.primary,
              fontSize: NODE_LABEL_FONT_SIZE,
              fontWeight: selected || hovered || data['landmark'] ? 650 : 500,
              lineHeight: 1.2,
              pointerEvents: 'none',
              position: 'absolute',
              textShadow: `0 0 2px ${canvas}, 0 0 3px ${canvas}, 0 0 4px ${canvas}`,
              // Past the rim a stack has around it.
              ...(members > 0 && { margin: 6 }),
              transform: `scale(var(${LABEL_SCALE}, 1)) ${shift}`,
              transformOrigin: origin,
              whiteSpace: 'nowrap',
            }}
          >
            {shortNodeLabel(name)}
          </span>
        ) : null}
      </div>
    </Tooltip>
  );
}

function CardNode({ data }: NodeProps) {
  const color = String(data['color']);
  const selected = Boolean(data['selected']);
  const members = Number(data['members'] ?? 0);
  const surface = {
    bgcolor: 'background.paper',
    border: 1,
    borderColor: selected ? 'primary.main' : 'divider',
    borderRadius: 1.5,
  } as const;
  return (
    <Tooltip
      title={String(data['hint'])}
      arrow
      disableInteractive
      enterDelay={400}
      placement="top"
    >
      <Box sx={{ cursor: 'pointer', height: '100%' }}>
        <Handle type="target" position={Position.Left} style={hiddenHandle} />
        <Handle type="source" position={Position.Right} style={hiddenHandle} />
        {/* A stack shows the cards under it. */}
        {members > 0
          ? [6, 3].map((offset) => (
              <Box
                key={offset}
                aria-hidden
                sx={{
                  ...surface,
                  inset: `${offset}px ${offset}px ${-offset}px`,
                  position: 'absolute',
                }}
              />
            ))
          : null}
        <Box
          sx={{
            ...surface,
            alignItems: 'center',
            boxShadow: (theme) =>
              selected ? `0 0 0 1px ${theme.palette.primary.main}` : 'none',
            display: 'flex',
            gap: 1,
            height: '100%',
            position: 'relative',
            px: 1.25,
            '&:hover': { borderColor: 'primary.main' },
          }}
        >
          <Box
            component="span"
            sx={{
              bgcolor: color,
              borderRadius: '50%',
              flexShrink: 0,
              height: 12,
              width: 12,
            }}
          />
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography
              noWrap
              sx={{
                fontSize: 15,
                fontWeight: 600,
                lineHeight: 1.2,
              }}
            >
              {String(data['label']).replace(/^https?:\/\//, '')}
            </Typography>
            <Typography
              noWrap
              sx={{ color: 'text.secondary', fontSize: 12.5, lineHeight: 1.25 }}
            >
              {String(data['group'])}
            </Typography>
          </Box>
          {members > 0 ? (
            <UnfoldMore sx={{ color: 'text.secondary', fontSize: 18 }} />
          ) : null}
        </Box>
      </Box>
    </Tooltip>
  );
}

// ─── Relationships ───────────────────────────────────────────────────────────

/** Points on the way between two nodes, and where those were at the time. */
interface Route {
  from: Point;
  to: Point;
  via: Point[];
}

function edgeShape(props: EdgeProps): EdgeShape {
  const { source, target, sourceX, sourceY, targetX, targetY, data } = props;
  const from = { x: sourceX, y: sourceY };
  const to = { x: targetX, y: targetY };
  const bend = Number(data?.['bend'] ?? 0);
  const fromRadius = Number(data?.['fromRadius'] ?? 0);
  if (data?.['layered']) {
    const size = data['fromSize'] as Size;
    if (source === target) {
      return loopEdge(
        { x: sourceX - size.width / 2, y: sourceY - size.height / 2 },
        EDGE_ARROW_LENGTH,
      );
    }
    const down = data['down'] as DownRoute | undefined;
    if (down) {
      const toSize = data['toSize'] as Size;
      const start = { x: from.x - size.width / 2, y: from.y + size.height / 2 };
      const top = { x: to.x + toSize.width / 2, y: to.y - toSize.height / 2 };
      const aside = start.x + top.x < 0 ? down.left : down.right;
      const direct = down.direct && top.y - start.y > 2 * EDGE_ARROW_LENGTH;
      return downEdge(start, top, direct ? null : aside, EDGE_ARROW_LENGTH);
    }
    // The route was worked out for where the cards were laid out, so moving
    // either of them leaves it.
    const route = data['route'] as Route | undefined;
    const still = (a: Point, b: Point) => Math.hypot(a.x - b.x, a.y - b.y) < 3;
    const via =
      route && still(route.from, from) && still(route.to, to) ? route.via : [];
    // Handles are on a card's right for what leaves and left for what
    // arrives; a relationship running back uses the facing sides instead.
    const back = to.x < from.x;
    const toWidth = (data['toSize'] as Size).width;
    const limit = size.height / 2 - 6;
    const shift = Math.max(-limit, Math.min(limit, bend * 0.7));
    return layerEdge(
      { x: from.x - (back ? size.width : 0), y: from.y + shift },
      { x: to.x + (back ? toWidth : 0), y: to.y + shift },
      via,
      EDGE_ARROW_LENGTH,
    );
  }
  if (source === target) {
    return loopEdge(
      { x: sourceX, y: sourceY - fromRadius - 2 },
      EDGE_ARROW_LENGTH,
    );
  }
  const route = data?.['route'] as Route | undefined;
  if (route) {
    return branchEdge(
      from,
      to,
      fromRadius,
      Number(data?.['toRadius'] ?? 0),
      carried(route, from, to),
      EDGE_ARROW_LENGTH,
    );
  }
  return starEdge(
    from,
    to,
    fromRadius,
    Number(data?.['toRadius'] ?? 0),
    bend,
    EDGE_ARROW_LENGTH,
  );
}

function RelationshipEdge(props: EdgeProps) {
  const { sourceX, sourceY, targetX, targetY, style, label, data } = props;
  const theme = useTheme();
  const { path, tip, labelAt } = edgeShape(props);
  const focused = Boolean(data?.['focused']);
  const layered = Boolean(data?.['layered']);
  // A label with no clear place waits for focus; it then sits on a plate,
  // since it may cross a dot or a name.
  const plated = Boolean(data?.['labelHidden']);
  const showLabel =
    Boolean(label) && !data?.['labelMuted'] && (!plated || focused);
  const at = labelAt(Number(data?.['labelT'] ?? 0.5));
  const color = focused ? theme.palette.text.primary : String(style?.stroke);
  const opacity =
    Number(style?.opacity ?? 1) * (focused ? 1 : Number(data?.['rest'] ?? 1));
  const canvas = theme.palette.background.default;
  return (
    <>
      <BaseEdge
        path={path}
        style={{
          ...style,
          opacity,
          stroke: color,
          strokeWidth: focused ? 2 : 1.25,
        }}
        interactionWidth={14}
      />
      <path
        aria-hidden
        d={`M0,0 L${-EDGE_ARROW_LENGTH},-4 L${-EDGE_ARROW_LENGTH},4 Z`}
        transform={`translate(${tip.x},${tip.y}) rotate(${tip.angle})`}
        fill={color}
        opacity={opacity}
      />
      {showLabel ? (
        <EdgeLabelRenderer>
          <div
            style={{
              color: focused
                ? theme.palette.text.primary
                : theme.palette.text.secondary,
              fontSize: RELATIONSHIP_LABEL_FONT_SIZE,
              lineHeight: 1,
              opacity: Number(style?.opacity ?? 1),
              pointerEvents: 'none',
              position: 'absolute',
              transform: `${
                layered
                  ? `translate(-50%, -50%) translate(${at.x}px, ${at.y}px) scale(var(${LABEL_SCALE}, 1))`
                  : `${relationshipLabelTransform(sourceX, sourceY, targetX, targetY, at.x, at.y, 0)} scale(var(${LABEL_SCALE}, 1)) translateY(${plated ? 0 : -RELATIONSHIP_LABEL_OFFSET}px)`
              }`,
              whiteSpace: 'nowrap',
              zIndex: plated ? 1001 : undefined,
              ...(plated || layered
                ? {
                    background: canvas,
                    borderRadius: 3,
                    padding: '1px 4px',
                  }
                : {
                    textShadow: `0 0 3px ${canvas}, 0 0 3px ${canvas}`,
                  }),
            }}
          >
            {label}
          </div>
        </EdgeLabelRenderer>
      ) : null}
    </>
  );
}

/** Focus rebuilds every node's data, but changes it for only a few. */
const drawnAlike = ({ data: a }: NodeProps, { data: b }: NodeProps) =>
  Object.keys({ ...a, ...b }).every(
    // Read by the chart, not by the node.
    (key) => key === 'focused' || a[key] === b[key],
  );
const nodeTypes = {
  star: memo(StarNode, drawnAlike),
  card: memo(CardNode, drawnAlike),
};
const edgeTypes = { relationship: RelationshipEdge };

// ─── Building the chart ──────────────────────────────────────────────────────

interface Drawn {
  id: string;
  name: string;
  group: string;
  hint: string;
  members: number;
}

function drawnNodes(
  nodes: GraphNode[],
  stacks: GraphStack[],
  nameOf: (node: GraphNode) => string,
  groupOf: (node: GraphNode) => string,
): Drawn[] {
  return [
    ...nodes.map((n) => {
      const name = nameOf(n);
      const group = groupOf(n);
      const id = graphNodeHoverId(n);
      return {
        id: String(n.id),
        name,
        group,
        hint: [name, group, ...(id === name ? [] : [id])].join(' · '),
        members: 0,
      };
    }),
    ...stacks.map((s) => ({
      id: s.id,
      name: `${s.members.length} nodes`,
      group: s.group,
      hint: `${s.members.length} ${s.group} nodes ${s.fold ? 'folded together' : s.loose ? 'with the same kinds of relationship' : 'with the same relationships'}. Select to show them all.`,
      members: s.members.length,
    })),
  ];
}

/** The nth relationship between each pair of nodes, and how many there are. */
function parallels(
  links: DrawnLink[],
): Map<string, { index: number; count: number; flip: boolean }> {
  const pairs = groupBy(links, (l) =>
    JSON.stringify([l.source, l.target].sort()),
  );
  return new Map(
    [...pairs.values()].flatMap((list) =>
      list.map((l, index) => [
        l.id,
        // Bends are measured from the direction of travel, so one going the
        // other way is flipped to keep to its own side.
        { index, count: list.length, flip: l.source > l.target },
      ]),
    ),
  );
}

/**
 * The relationships that carry a name in a chart of layers, and how far along
 * each it sits. A fan of one type, out of a node or into one, is named once,
 * on its middle line toward the end where the lines are apart.
 */
function fanLabels(
  links: Array<{ id: string; source: string; target: string; type?: string }>,
): Map<string, number> {
  const fans = new Map<string, string[]>();
  const keys = (l: (typeof links)[number]) => [
    JSON.stringify(['out', l.source, l.type]),
    JSON.stringify(['in', l.target, l.type]),
  ];
  for (const l of links) {
    for (const key of keys(l)) {
      const fan = fans.get(key);
      if (fan) fan.push(l.id);
      else fans.set(key, [l.id]);
    }
  }
  const named = new Map<string, number>();
  for (const l of links) {
    const [out, into] = keys(l).map((key) => fans.get(key)!);
    const fan = into.length > out.length ? into : out;
    if (fan[Math.floor((fan.length - 1) / 2)] === l.id) {
      named.set(l.id, fan.length === 1 ? 0.5 : fan === into ? 0.34 : 0.66);
    }
  }
  return named;
}

const EMPTY_FOLD: FoldedGraph = {
  nodes: [],
  stacks: [],
  links: [],
  stackOf: new Map(),
};
const NO_NODES: Drawn[] = [];

/** Whether a folded graph is more than to draw, unasked or `anyway`. */
const overBudget = ({ nodes, stacks, links }: FoldedGraph, anyway: boolean) => {
  const count = nodes.length + stacks.length;
  return anyway
    ? count > DRAW_MAX_NODES || links.length > DRAW_MAX_LINKS
    : count + links.length / 2 > DRAW_BUDGET;
};

const linkLabel = (l: DrawnLink) =>
  l.type && l.count > 1 ? `${l.type} ×${l.count}` : l.type;

// ─── View helpers ────────────────────────────────────────────────────────────

/** Zoom in steps of a quarter octave: names are placed anew at each. */
const zoomStep = (state: ReactFlowState) =>
  2 ** (Math.round(Math.log2(state.transform[2]) * 4) / 4);

/** Keeps LABEL_SCALE on the flow's root in step with the zoom. */
function LabelScale() {
  const store = useStoreApi();
  const zoom = useStore((state) => state.transform[2]);
  useLayoutEffect(() => {
    store
      .getState()
      .domNode?.style.setProperty(LABEL_SCALE, String(Math.max(1, 1 / zoom)));
  }, [store, zoom]);
  return null;
}

const centreOf = (node: Node): [number, number] => [
  node.position.x + (node.width ?? 0) / 2,
  node.position.y + (node.height ?? 0) / 2,
];

function useFit(
  layout: GraphLayout,
  mapped: boolean,
  phone: boolean,
  duration: number,
) {
  const { fitView } = useReactFlow();
  // Names stand beside the stars, and lines run beside the cards.
  const sides = layout === 'stars' ? '56px' : '24px';
  return useCallback(
    (animate = true) =>
      void fitView({
        duration: animate ? duration : 0,
        // Names hang off the stars, and the controls sit along the bottom.
        padding: {
          top: '20px',
          // The map takes a corner: cards keep to its left, and the stars, whose
          // names spread wider, above it.
          bottom:
            mapped && layout === 'stars' ? `${MAP_HEIGHT + 24}px` : '64px',
          left: phone ? sides : layout === 'stars' ? '96px' : '32px',
          right: phone
            ? sides
            : layout === 'stars'
              ? '96px'
              : mapped
                ? `${MAP_WIDTH + 24}px`
                : '32px',
        },
        maxZoom: layout === 'stars' ? 1.25 : 1.1,
      }),
    [fitView, layout, mapped, duration],
  );
}

/**
 * Fits every new chart, and refits one the panel is resized around until the
 * reader has moved it or selected something.
 */
function AutoFit({
  trigger,
  fit,
  heldRef,
  skip,
}: {
  trigger: unknown;
  fit: () => void;
  heldRef: React.RefObject<boolean>;
  /** The view is on its way to one node of the new chart instead. */
  skip: boolean;
}) {
  const initialized = useNodesInitialized();
  const width = useStore((state) => state.width);
  const height = useStore((state) => state.height);
  const fittedRef = useRef<unknown>(null);
  useEffect(() => {
    if (!initialized || width === 0 || height === 0) return undefined;
    if (fittedRef.current === trigger && heldRef.current) return undefined;
    // After the frame that places the rebuilt nodes. The chart only counts as
    // fitted once this runs: measuring its nodes restarts the effect first.
    const id = requestAnimationFrame(() => {
      fittedRef.current = trigger;
      if (!skip) fit();
    });
    return () => cancelAnimationFrame(id);
  }, [trigger, fit, heldRef, skip, initialized, width, height]);
  return null;
}

function GraphControls({
  layout,
  onLayout,
  onFit,
  duration,
  onFold,
}: {
  layout: GraphLayout;
  onLayout: (layout: GraphLayout) => void;
  onFit: () => void;
  duration: number;
  /** Absent when no stack is open. */
  onFold?: () => void;
}) {
  const { zoomIn, zoomOut } = useReactFlow();
  const buttons = [
    { title: 'Zoom out', icon: Remove, run: () => void zoomOut({ duration }) },
    { title: 'Zoom in', icon: Add, run: () => void zoomIn({ duration }) },
    { title: 'Fit to view', icon: CenterFocusStrong, run: onFit },
  ];
  return (
    <Panel position="bottom-left" style={{ margin: 12 }}>
      <Box
        sx={{
          alignItems: 'center',
          bgcolor: 'background.paper',
          border: 1,
          borderColor: 'divider',
          borderRadius: 1.5,
          display: 'flex',
          gap: 0.25,
          p: 0.5,
        }}
      >
        <ToggleButtonGroup
          exclusive
          size="small"
          aria-label="Layout"
          value={layout}
          onChange={(_, next: GraphLayout | null) => next && onLayout(next)}
          sx={{
            '& .MuiToggleButton-root': {
              border: 0,
              fontSize: '0.75rem',
              lineHeight: 1,
              minHeight: 32,
              px: 1.25,
              [NARROW_PANEL]: { px: 0.875 },
              textTransform: 'none',
            },
          }}
        >
          <ToggleButton value="layers">Layers</ToggleButton>
          <ToggleButton value="stars">Stars</ToggleButton>
        </ToggleButtonGroup>
        <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />
        {buttons.map(({ title, icon: Icon, run }) => (
          <Tooltip key={title} title={title}>
            <IconButton
              aria-label={title}
              onClick={run}
              sx={{ borderRadius: 1, height: 32, width: 32 }}
            >
              <Icon sx={{ fontSize: 18 }} />
            </IconButton>
          </Tooltip>
        ))}
        {onFold ? (
          <>
            <Divider orientation="vertical" flexItem sx={{ mx: 0.25 }} />
            <Button
              size="small"
              onClick={onFold}
              sx={{
                fontSize: '0.75rem',
                minHeight: 32,
                minWidth: 0,
                px: 0.75,
                textTransform: 'none',
                whiteSpace: 'nowrap',
              }}
            >
              Fold stacks
            </Button>
          </>
        ) : null}
      </Box>
    </Panel>
  );
}

/**
 * The search field. A narrow panel shows a button in its place until it is
 * open, when it has the strip to itself.
 */
function GraphSearch({
  value,
  matches,
  open,
  onOpenChange,
  onChange,
  onNext,
}: {
  value: string;
  matches: number;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChange: (value: string) => void;
  onNext: () => void;
}) {
  const fieldRef = useRef<HTMLInputElement>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const wasOpen = useRef(open);
  // Before paint, so focus moves in the same tap and a phone raises its
  // keyboard.
  useLayoutEffect(() => {
    if (wasOpen.current === open) return;
    wasOpen.current = open;
    (open ? fieldRef : buttonRef).current?.focus();
  }, [open]);
  const close = () => {
    onChange('');
    onOpenChange(false);
  };
  const narrowOnly = (shown: boolean) => ({
    display: 'none',
    [NARROW_PANEL]: {
      display: shown ? 'inline-flex' : 'none',
      flexShrink: 0,
      height: 44,
      width: 44,
    },
  });
  return (
    <>
      <IconButton
        ref={buttonRef}
        aria-label="Search nodes"
        onClick={() => onOpenChange(true)}
        sx={narrowOnly(!open)}
      >
        <Search fontSize="small" />
      </IconButton>
      <TextField
        size="small"
        placeholder="Find a node"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === 'Enter') onNext();
          if (event.key === 'Escape') {
            if (open) close();
            else onChange('');
          }
        }}
        sx={{
          alignSelf: 'center',
          flexShrink: 0,
          width: 220,
          [NARROW_PANEL]: {
            display: open ? 'inline-flex' : 'none',
            flex: 1,
            ml: -1,
            width: 'auto',
          },
        }}
        slotProps={{
          htmlInput: {
            ref: fieldRef,
            'aria-label': 'Find a node',
            enterKeyHint: 'search',
          },
          input: {
            startAdornment: (
              <InputAdornment position="start">
                <Search fontSize="small" />
              </InputAdornment>
            ),
            endAdornment: value ? (
              <InputAdornment position="end">
                <Typography variant="caption" role="status">
                  {matches === 0 ? 'No match' : matches}
                </Typography>
              </InputAdornment>
            ) : undefined,
          },
        }}
      />
      <IconButton
        aria-label="Close search"
        onClick={close}
        sx={narrowOnly(open)}
      >
        <Close fontSize="small" />
      </IconButton>
    </>
  );
}

/** Over the chart while the next is worked out, or when it could not be. */
function GraphStatus({ nodes, failed }: { nodes: number; failed: boolean }) {
  return (
    <Panel position="top-center" style={{ margin: 12 }}>
      <Box
        role="status"
        sx={{
          alignItems: 'center',
          bgcolor: 'background.paper',
          border: 1,
          borderColor: 'divider',
          borderRadius: 1.5,
          display: 'flex',
          gap: 1,
          px: 1.5,
          py: 0.75,
          // Most are ready before anyone would read this.
          animation: 'graph-status 150ms 250ms backwards',
          '@keyframes graph-status': { from: { opacity: 0 } },
        }}
      >
        {failed ? null : <CircularProgress size={14} />}
        <Typography variant="body2">
          {failed
            ? 'The graph could not be laid out. Its results are in Table and Raw.'
            : `Laying out ${nodes.toLocaleString()} nodes…`}
        </Typography>
      </Box>
    </Panel>
  );
}

// ─── Canvas ──────────────────────────────────────────────────────────────────

interface GraphCanvasProps {
  graph: GraphData;
  nodeLabelKey: string;
  nodeColorByKey: string;
  fillHeight: boolean;
  view: GraphView;
  onViewChange: (change: Partial<GraphView>) => void;
}

function Canvas({
  graph,
  nodeLabelKey,
  nodeColorByKey,
  fillHeight,
  view,
  onViewChange,
}: GraphCanvasProps) {
  const theme = useTheme();
  const mode = theme.palette.mode;
  const edgeColor = theme.palette.text.secondary;
  const { getEdges, getNode, getNodes, getNodesBounds, setCenter } =
    useReactFlow();
  const reducedMotion = useMediaQuery('(prefers-reduced-motion: reduce)');
  const duration = reducedMotion ? 0 : MOVE_MS;
  // Beside the graph, the details would leave it a sliver on a small screen,
  // so they open as a sheet over its foot there.
  const narrow = useMediaQuery(theme.breakpoints.down('md'), { noSsr: true });
  // A phone gets fewer, larger things: more folds, and layers run down.
  const phone = useMediaQuery(theme.breakpoints.down('sm'), { noSsr: true });

  const nameOf = useCallback(
    (n: GraphNode) => String(readGraphValue(n, nodeLabelKey) ?? n.id ?? ''),
    [nodeLabelKey],
  );
  const groupOf = useCallback(
    (n: GraphNode) => String(readGraphValue(n, nodeColorByKey) ?? 'default'),
    [nodeColorByKey],
  );
  const colorOf = useMemo(() => {
    const severityGraph = graph.nodes.some((n) => severityOf(groupOf(n)));
    return (group: string) =>
      nodeColor(group, chartColorsFor(mode), mode, severityGraph);
  }, [graph, groupOf, mode]);
  const nodesById = useMemo(
    () => new Map(graph.nodes.map((n) => [String(n.id), n])),
    [graph],
  );
  const types = useMemo(() => relationshipTypes(graph.links), [graph]);

  // ── The chart: what is drawn, and where ─────────────────────────────────
  const refold = useCallback(
    (folding: Folding) =>
      foldGraph(graph.nodes, graph.links, groupOf, folding, phone),
    [graph, groupOf, phone],
  );
  const foldable = graph.nodes.length + graph.links.length <= FOLD_MAX;
  const wantedFold = useMemo(
    () => (foldable ? refold(view.folding) : EMPTY_FOLD),
    [foldable, refold, view.folding],
  );
  const drawAnyway = view.drawAnyway === graph;
  const tooLarge = !foldable || overBudget(wantedFold, drawAnyway);
  const maxHeight = phone ? 1600 : fillHeight ? 1050 : 640;
  const wanted = useMemo(() => {
    if (tooLarge) return null;
    const { nodes, stacks, links } = wantedFold;
    const drawn = drawnNodes(nodes, stacks, nameOf, groupOf);
    return {
      of: { graph, folded: wantedFold, drawn },
      request: {
        cards: drawn.map(({ id, name, group, members }) => ({
          id,
          name,
          group,
          members,
        })),
        links: links.map(({ id, source, target, type, count }) => ({
          id,
          source,
          target,
          type,
          count,
        })),
        layout: view.layout,
        labelled: links.length <= EDGE_LABEL_LIMIT,
        phone,
        maxHeight,
      },
    };
  }, [
    tooLarge,
    graph,
    wantedFold,
    nameOf,
    groupOf,
    view.layout,
    phone,
    maxHeight,
  ]);
  const { settled, pending, failed } = useArrangement(wanted);
  // What is on screen: until a chart is ready, the last one of these results.
  const current = settled?.of.graph === graph && !tooLarge ? settled : null;
  const folded = current?.of.folded ?? EMPTY_FOLD;
  const drawn = current?.of.drawn ?? NO_NODES;
  const labelled = folded.links.length <= EDGE_LABEL_LIMIT;
  const arrangement = current?.arrangement ?? null;
  const layout: GraphLayout = arrangement?.layout ?? view.layout ?? 'stars';

  const chart = useMemo(() => {
    if (!arrangement) return { nodes: [], edges: [] };
    const { centres, degrees, diameters, sizes, routes, down } = arrangement;
    const cards = sizes !== null;
    const branches = !cards && routes !== null;
    const sizeOf = (id: string): Size => {
      const d = diameters.get(id) ?? DOT_MIN;
      return sizes?.get(id) ?? { width: d, height: d };
    };
    // Tells this chart's nodes from those of the one it replaces.
    const id = {};
    const nodes: Node[] = drawn.map((n) => {
      const centre = centres.get(n.id) ?? { x: 0, y: 0 };
      const { width, height } = sizeOf(n.id);
      return {
        id: n.id,
        type: cards ? 'card' : 'star',
        ariaLabel: n.hint,
        // Layouts give centres; React Flow places a node by its corner.
        position: { x: centre.x - width / 2, y: centre.y - height / 2 },
        width,
        height,
        data: {
          // A stack among the stars has its count on it already.
          label: n.members > 0 && !cards ? n.group : n.name,
          chart: id,
          group: n.group,
          color: colorOf(n.group),
          hint: n.hint,
          members: n.members,
          degree: degrees.get(n.id) ?? 0,
          diameter: diameters.get(n.id),
        },
      };
    });

    const dashes = new Map(types.map(({ type, dash }) => [type, dash]));
    const nth = parallels(folded.links);
    const named = fanLabels(folded.links);
    const edges: Edge[] = folded.links.map((l) => {
      const place = nth.get(l.id)!;
      const bend = parallelBend(place.index, place.count);
      const from = centres.get(l.source)!;
      const to = centres.get(l.target)!;
      const via = routes?.get(l.id);
      const downRoute = down?.get(l.id);
      // Handles are on a card's sides, and at a star's centre.
      const side = (id: string) => (cards ? sizeOf(id).width / 2 : 0);
      return {
        id: l.id,
        type: 'relationship',
        source: l.source,
        target: l.target,
        label: downRoute ? downRoute.label : linkLabel(l),
        ariaLabel: `${l.type ?? 'Relationship'} from ${l.source} to ${l.target}`,
        style: {
          stroke: edgeColor,
          ...(l.type && dashes.get(l.type)
            ? { strokeDasharray: dashes.get(l.type) }
            : {}),
        },
        data: {
          relType: l.type ?? null,
          bend: place.flip && !cards ? -bend : bend,
          labelT: named.get(l.id) ?? 0.5,
          // Many lines are a texture; they thin out so the stars carry it.
          rest: via && branches ? 0.5 : folded.links.length > 150 ? 0.3 : 0.55,
          fromRadius: (diameters.get(l.source) ?? DOT_MIN) / 2,
          toRadius: (diameters.get(l.target) ?? DOT_MIN) / 2,
          layered: cards,
          down: downRoute,
          fromSize: sizeOf(l.source),
          toSize: sizeOf(l.target),
          labelHidden:
            cards &&
            !downRoute &&
            !(labelled && (named.has(l.id) || l.count > 1)),
          route: via && {
            from: { x: from.x + side(l.source), y: from.y },
            to: { x: to.x - side(l.target), y: to.y },
            via,
          },
        },
      };
    });
    return { nodes, edges };
  }, [arrangement, folded, drawn, types, colorOf, edgeColor, labelled]);

  const [nodes, setNodes, onNodesChange] = useNodesState<Node>(chart.nodes);
  useEffect(() => setNodes(chart.nodes), [chart, setNodes]);
  // The chart whose nodes are in place, a render behind the one worked out.
  const placed = nodes[0]?.data['chart'];

  // ── Focus: what is lit, derived from what the reader is pointing at ─────
  const [hovered, setHovered] = useState<string | null>(null);
  const [legendFocus, setLegendFocus] = useState<LegendFocus | null>(null);
  const [search, setSearch] = useState('');
  const [searching, setSearching] = useState(false);
  const [matchIndex, setMatchIndex] = useState(-1);

  const matches = useMemo(() => {
    const term = search.trim().toLowerCase();
    if (!term) return null;
    return graph.nodes
      .filter((n) =>
        `${nameOf(n)}\n${graphNodeHoverId(n)}`.toLowerCase().includes(term),
      )
      .map((n) => String(n.id));
  }, [graph, search, nameOf]);

  // A refresh may leave out what was selected; nothing is then.
  const selection =
    view.selected &&
    (view.selected.kind === 'node'
      ? nodesById.has(view.selected.id)
      : wantedFold.links.some((l) => l.id === view.selected?.id))
      ? view.selected
      : null;
  const selectedDrawn =
    selection && (folded.stackOf.get(selection.id) ?? selection.id);
  const focusId = selectedDrawn ?? hovered;
  const zoom = Math.min(1, useStore(zoomStep));

  // Names are placed in screen pixels at the current zoom step, once for
  // wherever the stars are: focus then moves only the few it lights.
  const names = useMemo(() => {
    if (layout === 'layers') return null;
    const centres = new Map<string, Point>();
    const diameters = new Map<string, number>();
    for (const n of nodes) {
      const d = Number(n.data['diameter'] ?? DOT_MIN);
      centres.set(n.id, {
        x: (n.position.x + d / 2) * zoom,
        y: (n.position.y + d / 2) * zoom,
      });
      diameters.set(n.id, d * zoom);
    }
    return placeNodeLabels(
      nodes.map((n) => ({
        id: n.id,
        label: String(n.data['label']),
        degree: Number(n.data['degree']),
      })),
      centres,
      diameters,
    );
  }, [nodes, layout, zoom]);

  const shown = useMemo(() => {
    let lit: { nodes: Node[]; edges: Edge[] };
    if (matches && !selectedDrawn) {
      const ids = new Set(matches.map((id) => folded.stackOf.get(id) ?? id));
      lit = applySetFocus(nodes, chart.edges, ids, edgeColor);
    } else if (legendFocus) {
      const apply =
        legendFocus.kind === 'group' ? applyGroupFocus : applyTypeFocus;
      lit = apply(nodes, chart.edges, legendFocus.value, edgeColor);
    } else {
      lit = applyFocusOpacity(nodes, chart.edges, focusId, edgeColor);
    }
    const quiet =
      lit.edges.filter((e) => e.data?.['focused']).length > FOCUS_LABEL_LIMIT;

    if (!names) {
      const lines = lit.edges
        .filter((e) => e.data?.['focused'])
        .map(({ id, source, target, data }) => ({
          id,
          source,
          target,
          type: String(data?.['relType']),
        }));
      const named = fanLabels(lines);
      const cardOf = new Map(nodes.map((n) => [n.id, n]));
      // A name keeps its size on screen, so it needs room between the cards.
      const cramped = (e: Edge) => {
        const from = cardOf.get(e.source);
        const to = cardOf.get(e.target);
        if (!from || !to) return true;
        const down = e.data?.['down'] as DownRoute | undefined;
        if (down) {
          return (
            !down.label ||
            LAYER_GAP * zoom < 20 ||
            down.label.length * CAPITAL_WIDTH + 12 > down.labelRoom * zoom
          );
        }
        if (from === to) return false;
        const [left, right] =
          from.position.x < to.position.x ? [from, to] : [to, from];
        const gap = right.position.x - left.position.x - (left.width ?? 0);
        const name = String(e.label ?? '').length * LABEL_CHAR_WIDTH;
        return gap * zoom < name + 2 * EDGE_ARROW_LENGTH;
      };
      return {
        nodes: lit.nodes.map((n) => ({
          ...n,
          data: { ...n.data, selected: n.id === selectedDrawn },
        })),
        edges: lit.edges.map((e) => ({
          ...e,
          data: {
            ...e.data,
            labelT: named.get(e.id) ?? e.data?.['labelT'],
            labelMuted:
              Boolean(e.data?.['labelMuted']) ||
              (Boolean(e.data?.['focused']) &&
                !e.data?.['down'] &&
                !named.has(e.id)) ||
              cramped(e),
          },
        })),
      };
    }

    // Relationships stop short of the selected star's orbit.
    const orbit = (ORBIT_GAP + 2) / zoom;
    const { centres, diameters } = names;
    const places = lightNodeLabels(
      names,
      new Set(lit.nodes.filter((n) => n.data['focused']).map((n) => n.id)),
    );
    const labels = placeEdgeLabels(
      chart.edges.map((e) => ({
        source: e.source,
        target: e.target,
        type: e.label ? String(e.label) : undefined,
      })),
      centres,
      diameters,
      [...places.values()].flatMap((n) => (n.box ? [n.box] : [])),
      // Past the limit only what is in focus shows its name, and only a few.
      (i) => labelled || (!quiet && Boolean(lit.edges[i].data?.['focused'])),
    );
    return {
      nodes: lit.nodes.map((n) => ({
        ...n,
        data: {
          ...n.data,
          selected: n.id === selectedDrawn,
          labelSide: places.get(n.id)?.side ?? null,
          landmark: Number(n.data['degree']) >= 8,
        },
      })),
      edges: lit.edges.map((e, i) => {
        const hidden = labels[i].labelHidden || !labelled;
        const from = centres.get(e.source);
        const to = centres.get(e.target);
        // Focus shows a name over its neighbours, but not over the very stars
        // it joins. A rebuilt chart's nodes arrive a render after its edges.
        const short =
          !from ||
          !to ||
          (e.source !== e.target &&
            Math.hypot(from.x - to.x, from.y - to.y) <
              (labels[i].label?.length ?? 0) * LABEL_CHAR_WIDTH +
                ((diameters.get(e.source) ?? 0) +
                  (diameters.get(e.target) ?? 0)) /
                  2 +
                4 * EDGE_ARROW_LENGTH);
        return {
          ...e,
          label: labels[i].label,
          data: {
            ...e.data,
            ...(e.source === selectedDrawn && {
              fromRadius: Number(e.data?.['fromRadius']) + orbit,
            }),
            ...(e.target === selectedDrawn && {
              toRadius: Number(e.data?.['toRadius']) + orbit,
            }),
            labelT: labels[i].labelT,
            labelHidden: hidden,
            labelMuted:
              Boolean(e.data?.['labelMuted']) || (hidden && (quiet || short)),
          },
        };
      }),
    };
  }, [
    nodes,
    chart,
    matches,
    legendFocus,
    focusId,
    selectedDrawn,
    folded,
    names,
    zoom,
    labelled,
    edgeColor,
  ]);

  // ── Moving around ───────────────────────────────────────────────────────
  const mapped = drawn.length >= MAP_MIN_NODES && !narrow;
  const fit = useFit(layout, mapped, phone, duration);
  const heldRef = useRef(false);
  const store = useStoreApi();
  const panelWidth = useStore((state) => state.width);
  // A node to go to once the chart that draws it is in place.
  const [destination, setDestination] = useState<{
    id: string;
    /**
     * Pan only if it is out of view, centre it, or frame it with its neighbours
     * in the chart that is about to replace this one.
     */
    how: 'reveal' | 'centre' | 'frame';
  } | null>(null);
  useEffect(() => {
    if (!destination || pending) return undefined;
    // Once the refit that follows opening a stack, or the resize that follows
    // opening the details, has settled.
    const id = setTimeout(() => {
      const node = getNode(destination.id);
      if (node) {
        const { width, height, transform } = store.getState();
        const [panX, panY, scale] = transform;
        const near = new Set([destination.id]);
        for (const e of getEdges()) {
          if (e.source === destination.id) near.add(e.target);
          if (e.target === destination.id) near.add(e.source);
        }
        const around = getNodesBounds([...near]);
        const inView =
          around.x * scale + panX >= 0 &&
          (around.x + around.width) * scale + panX <= width &&
          around.y * scale + panY >= 0 &&
          (around.y + around.height) * scale + panY <= height - 64;
        const scaleFor = (box: { width: number; height: number }) =>
          Math.min((width - 48) / box.width, (height - 112) / box.height);
        const zoomToFit = scaleFor(around);
        if (destination.how === 'frame') {
          const everything = getNodesBounds(getNodes());
          if (layout === 'stars' || scaleFor(everything) >= NEAR_MIN_ZOOM) {
            fit();
          } else {
            // Too much to read at once: the node and what it is joined to, or
            // as much of that as stays legible.
            const next = Math.min(1, Math.max(NEAR_MIN_ZOOM, zoomToFit));
            const [x, y] =
              zoomToFit >= NEAR_MIN_ZOOM
                ? centreOf({ ...node, ...around, position: around })
                : centreOf(node);
            void setCenter(x, y + 32 / next, { zoom: next, duration });
          }
        } else if (destination.how === 'centre') {
          void setCenter(...centreOf(node), {
            zoom: Math.max(1, scale),
            duration,
          });
        } else if (!inView && zoomToFit >= NEAR_MIN_ZOOM) {
          const next = Math.min(scale, zoomToFit);
          void setCenter(
            around.x + around.width / 2,
            around.y + around.height / 2 + 32 / next,
            { zoom: next, duration },
          );
        } else if (!inView) {
          // Its neighbours are too many to show at once; keep to the node.
          const [x, y] = centreOf(node);
          const at = { x: x * scale + panX, y: y * scale + panY };
          const w = ((node.width ?? 0) / 2) * scale;
          if (at.x < w || at.x > width - w || at.y < 24 || at.y > height - 64) {
            void setCenter(x, y, { zoom: scale, duration });
          }
        }
      }
      setDestination(null);
    }, 100);
    return () => clearTimeout(id);
  }, [
    destination,
    pending,
    placed,
    panelWidth,
    layout,
    fit,
    getNode,
    getNodes,
    getEdges,
    getNodesBounds,
    setCenter,
    store,
    duration,
  ]);

  const select = (kind: 'node' | 'link', id: string) => {
    setLegendFocus(null);
    setHovered(null);
    heldRef.current = true;
    onViewChange({ selected: { kind, id } });
    // Opening the details narrows the chart, and may cover what was selected.
    if (kind === 'node') setDestination({ id, how: 'reveal' });
  };
  const clear = () => {
    setLegendFocus(null);
    setHovered(null);
    onViewChange({ selected: null });
  };
  /**
   * Selects a node wherever it is, opening the stack it is folded into. Where
   * that would be too much to draw only the node leaves it, and where even that
   * would be, the stack is shown in its place.
   */
  const goTo = (id: string) => {
    // As asked for, which may not be on screen yet.
    const stack = wantedFold.stackOf.get(id);
    let folding = view.folding;
    let shownAs = id;
    if (stack) {
      const open = (only: boolean) =>
        withOpened(view.folding, new Set([id]), refold, only);
      const fits = (next: Folding) => !overBudget(refold(next), drawAnyway);
      let next = open(phone);
      if (!phone && !fits(next)) next = open(true);
      if (fits(next)) folding = next;
      else shownAs = stack;
    }
    setLegendFocus(null);
    setHovered(null);
    onViewChange({ selected: { kind: 'node', id }, folding });
    heldRef.current = true;
    setDestination({ id: shownAs, how: 'centre' });
  };
  /** Keeps the view on a node through a fold; a small screen fits it all. */
  const frame = (id: string) => {
    heldRef.current = true;
    if (narrow) {
      setDestination(null);
      return;
    }
    setDestination({ id, how: 'frame' });
  };
  const activate = (id: string) => {
    const stack = folded.stacks.find((s) => s.id === id);
    if (stack) {
      setHovered(null);
      const ids = new Set(stack.members.map((m) => String(m.id)));
      onViewChange({
        folding: stack.loose
          ? // Into smaller stacks of those alike, where there are any.
            { ...view.folding, split: [...view.folding.split, ...ids] }
          : withOpened(view.folding, ids, refold),
      });
      if (selectedNode) frame(String(selectedNode.id));
    } else select('node', id);
  };
  /** How far up the sheet is, for the selection it was moved for. */
  const [sheet, setSheet] = useState<{ id: string; stop: SheetStop } | null>(
    null,
  );
  const sheetStop =
    sheet && sheet.id === view.selected?.id ? sheet.stop : 'peek';
  const setSheetStop = (stop: SheetStop) =>
    setSheet(view.selected && { id: view.selected.id, stop });
  /** Folds the selected node's relationships, or opens the stacks they are in. */
  const toggleRelations = (groups: ConnectionGroup[], fold: boolean) => {
    if (!selectedNode) return;
    const node = String(selectedNode.id);
    setHovered(null);
    onViewChange({
      folding: groups.reduce((folding, { type, outgoing, nodes: far }) => {
        const relation = { node, type, outgoing };
        const ids = new Set(far.map((n) => n.id));
        return fold
          ? withFold(folding, relation, ids)
          : withOpened(folding, ids, refold, phone);
      }, view.folding),
    });
    // Out of the way of what changed.
    setSheet(null);
    frame(node);
  };
  const activateEdge = (id: string) => {
    const link = folded.links.find((l) => l.id === id);
    if (link?.original) select('link', id);
    else if (link)
      activate(link.source.startsWith('stack:') ? link.source : link.target);
  };

  // ── Details ─────────────────────────────────────────────────────────────
  const selectedNode =
    view.selected?.kind === 'node' ? nodesById.get(view.selected.id) : null;
  const selectedLink =
    view.selected?.kind === 'link'
      ? wantedFold.links.find((l) => l.id === view.selected?.id)?.original
      : null;
  const connections = useMemo<ConnectionGroup[]>(() => {
    if (!selectedNode) return [];
    const own = String(selectedNode.id);
    const groups = new Map<string, ConnectionGroup>();
    const add = (type: string, outgoing: boolean, id: string) => {
      const node = nodesById.get(id);
      if (!node) return;
      const key = JSON.stringify([type, outgoing]);
      const group = groups.get(key) ?? {
        type,
        outgoing,
        nodes: [],
        folded: null,
      };
      group.nodes.push({
        id,
        name: nameOf(node),
        color: colorOf(groupOf(node)),
      });
      groups.set(key, group);
    };
    for (const link of graph.links) {
      const [source, target] = linkEnds(link);
      if (source === own) add(link.type ?? '', true, target);
      if (target === own && source !== own) add(link.type ?? '', false, source);
    }
    const links = graph.links.map((link) => {
      const [source, target] = linkEnds(link);
      return { source, target, type: link.type };
    });
    return [...groups.values()].map((group) => {
      const far = [...foldedNeighbours({ node: own, ...group }, links)];
      if (far.some((id) => wantedFold.stackOf.has(id))) {
        return { ...group, folded: true };
      }
      // Only nodes of one group fold together, so two have to share one.
      const kinds = far.flatMap((id) => {
        const node = nodesById.get(id);
        return node ? [groupOf(node)] : [];
      });
      return {
        ...group,
        folded: new Set(kinds).size < kinds.length ? false : null,
      };
    });
  }, [selectedNode, graph, wantedFold, nodesById, nameOf, colorOf, groupOf]);

  const legendGroups = useMemo<LegendGroup[]>(() => {
    const counts = new Map<string, number>();
    for (const n of graph.nodes) {
      const group = groupOf(n);
      counts.set(group, (counts.get(group) ?? 0) + 1);
    }
    return [...counts]
      .sort((a, b) => b[1] - a[1])
      .map(([group, count]) => ({ group, count, color: colorOf(group) }));
  }, [graph, groupOf, colorOf]);

  const detail: { type: 'node' | 'link'; data: GraphNode | GraphLink } | null =
    selectedNode
      ? { type: 'node', data: selectedNode }
      : selectedLink
        ? { type: 'link', data: selectedLink }
        : null;
  const detailTitle = selectedNode
    ? nameOf(selectedNode)
    : (selectedLink?.type ?? 'Relationship');
  const joined = connections.reduce(
    (sum, group) => sum + group.nodes.length,
    0,
  );
  const detailSummary = selectedNode
    ? `${groupOf(selectedNode)} · ${joined} ${joined === 1 ? 'connection' : 'connections'}`
    : 'Relationship';
  const detailBody = detail ? (
    <>
      <GraphConnections
        key={view.selected?.id}
        groups={connections}
        onSelect={goTo}
        onToggle={toggleRelations}
      />
      <GraphDetailPanel type={detail.type} data={detail.data} />
    </>
  ) : null;

  const foldStacks =
    foldable &&
    (view.folding.open.length + view.folding.split.length > 0 ||
      view.folding.folds.some((f) => f.except))
      ? () =>
          onViewChange({
            folding: {
              open: [],
              split: [],
              folds: view.folding.folds.map((f) => ({
                ...f,
                except: undefined,
              })),
            },
            selected: null,
          })
      : undefined;

  if (tooLarge) {
    const count = (n: number) => n.toLocaleString();
    const {
      nodes: loose,
      stacks,
      links,
    } = foldable ? wantedFold : { ...graph, stacks: [] };
    const drawable = foldable && !overBudget(wantedFold, true);
    return (
      <Box
        role="status"
        sx={{
          alignItems: 'center',
          display: 'flex',
          flexDirection: 'column',
          gap: 1,
          justifyContent: 'center',
          p: 3,
          textAlign: 'center',
          ...(fillHeight ? { flex: 1, minHeight: 0 } : { height: 450 }),
        }}
      >
        <Typography variant="body1">
          {count(loose.length + stacks.length)} nodes and {count(links.length)}{' '}
          relationships are too many to draw{drawable ? ' quickly' : ''}
        </Typography>
        <Typography
          variant="body2"
          sx={{ color: 'text.secondary', maxWidth: '52ch' }}
        >
          {drawable
            ? 'Drawing them may stop the page responding for a few seconds. Everything is in Table and Raw.'
            : foldStacks
              ? 'Fold the stacks again to go back to the graph, or see everything in Table or Raw.'
              : 'See the results in Table or Raw, or return fewer of them to get a graph.'}
        </Typography>
        <Box sx={{ display: 'flex', gap: 1 }}>
          {foldStacks ? (
            <Button onClick={foldStacks}>Fold stacks</Button>
          ) : null}
          {drawable ? (
            <Button onClick={() => onViewChange({ drawAnyway: graph })}>
              Draw anyway
            </Button>
          ) : null}
        </Box>
      </Box>
    );
  }

  return (
    <>
      <GraphLegend
        groups={legendGroups}
        types={types}
        nodeCount={graph.nodes.length}
        linkCount={graph.links.length}
        edgeColor={edgeColor}
        active={legendFocus}
        onToggle={(focus) => {
          const same =
            legendFocus?.kind === focus.kind &&
            legendFocus.value === focus.value;
          setSearch('');
          onViewChange({ selected: null });
          setLegendFocus(same ? null : focus);
        }}
        searching={searching}
        search={
          graph.nodes.length >= SEARCH_MIN_NODES ? (
            <GraphSearch
              value={search}
              matches={matches?.length ?? 0}
              open={searching}
              onOpenChange={setSearching}
              onChange={(value) => {
                setSearch(value);
                setMatchIndex(-1);
                clear();
              }}
              onNext={() => {
                if (!matches?.length) return;
                const next = (matchIndex + 1) % matches.length;
                setMatchIndex(next);
                goTo(matches[next]);
              }}
            />
          ) : undefined
        }
      />
      <Box
        sx={{
          display: 'flex',
          position: 'relative',
          ...(fillHeight ? { flex: 1, minHeight: 0 } : { height: 450 }),
        }}
        onKeyDown={(event) => {
          if (event.key === 'Escape') clear();
        }}
      >
        <Box
          sx={{
            flex: 1,
            // The chart ends where the sheet's strip begins.
            mb: detail && narrow ? `${SHEET_PEEK}px` : 0,
            minHeight: 0,
            minWidth: 0,
            '& .react-flow__node:focus-visible': {
              borderRadius: layout === 'layers' ? 1.5 : '50%',
              outline: '2px solid',
              outlineColor: 'primary.main',
              outlineOffset: 3,
            },
          }}
          // React Flow turns Enter on a focused element into its own
          // selection, which this chart does not use.
          onKeyDown={(event) => {
            if (event.key !== 'Enter' && event.key !== ' ') return;
            const target = event.target as HTMLElement;
            const id = target.dataset['id'];
            if (!id) return;
            event.preventDefault();
            if (target.classList.contains('react-flow__node')) activate(id);
            else if (target.classList.contains('react-flow__edge'))
              activateEdge(id);
          }}
        >
          <ReactFlow
            nodes={shown.nodes}
            edges={shown.edges}
            onNodesChange={onNodesChange}
            onNodeClick={(_, node) => activate(node.id)}
            onNodeMouseEnter={(_, node) => setHovered(node.id)}
            onNodeMouseLeave={() => setHovered(null)}
            onEdgeClick={(_, edge) => activateEdge(edge.id)}
            onPaneClick={clear}
            onMoveStart={(event) => {
              // Moves the chart makes itself carry no event.
              if (event) heldRef.current = true;
            }}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            nodesConnectable={false}
            deleteKeyCode={null}
            proOptions={{ hideAttribution: true }}
            minZoom={0.05}
            maxZoom={4}
            style={{ background: theme.palette.background.default }}
          >
            <LabelScale />
            <AutoFit
              trigger={placed}
              fit={fit}
              heldRef={heldRef}
              skip={destination !== null && destination.how !== 'reveal'}
            />
            <GraphControls
              layout={view.layout ?? layout}
              onLayout={(next) => onViewChange({ layout: next })}
              onFit={fit}
              duration={duration}
              onFold={foldStacks}
            />
            {mapped ? (
              <MiniMap
                pannable
                zoomable
                ariaLabel="Overview map"
                nodeColor={(n) => String(n.data['color'])}
                nodeBorderRadius={layout === 'stars' ? 99 : 4}
                bgColor={theme.palette.background.paper}
                maskColor={theme.palette.action.focus}
                style={{
                  border: `1px solid ${theme.palette.divider}`,
                  borderRadius: 6,
                  height: MAP_HEIGHT,
                  margin: 12,
                  overflow: 'hidden',
                  width: MAP_WIDTH,
                }}
              />
            ) : null}
            <Background
              variant={BackgroundVariant.Dots}
              color={theme.palette.divider}
              gap={24}
              size={1.5}
            />
            {pending || failed ? (
              <GraphStatus
                nodes={wantedFold.nodes.length + wantedFold.stacks.length}
                failed={failed}
              />
            ) : null}
          </ReactFlow>
        </Box>

        {detail && narrow ? (
          <GraphDetailSheet
            title={detailTitle}
            summary={detailSummary}
            stop={sheetStop}
            onStop={setSheetStop}
            onClose={clear}
          >
            {detailBody}
          </GraphDetailSheet>
        ) : null}
        {detail && !narrow ? (
          <Box
            component="aside"
            aria-label="Details"
            sx={{
              borderLeft: 1,
              // After the border shorthand, which would reset it.
              borderColor: 'divider',
              flexShrink: 0,
              overflow: 'auto',
              p: 2,
              width: DETAIL_WIDTH,
            }}
          >
            <Box sx={{ alignItems: 'start', display: 'flex', gap: 1, mb: 1.5 }}>
              <Typography
                variant="h5"
                component="h4"
                sx={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}
              >
                {detailTitle}
              </Typography>
              <IconButton
                size="small"
                aria-label="Close details"
                onClick={clear}
                sx={{ mr: -0.75, mt: -0.5 }}
              >
                <Close fontSize="small" />
              </IconButton>
            </Box>
            {detailBody}
          </Box>
        ) : null}
      </Box>
    </>
  );
}

/** A query's graph: its key, its chart, and the details of what is selected. */
export default function GraphCanvas(props: GraphCanvasProps) {
  return (
    <ReactFlowProvider>
      <Canvas {...props} />
    </ReactFlowProvider>
  );
}
