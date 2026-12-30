import { memo, useEffect, useMemo, useRef, useState } from 'react';
import {
  Box,
  Card,
  CardContent,
  CardHeader,
  Divider,
  Grid,
  Tab,
  Tabs,
  Typography,
} from '@mui/material';
import CypherTable from 'src/components/reports/CypherTable';
import Error from '@mui/icons-material/Error';
import {
  useLazyCypherQuery,
  useLazyHistoryQuery,
} from 'src/hooks/useCypherQuery';
import QueryValidationBadge from 'src/components/reports/QueryValidationBadge';
import { GraphPanelSkeleton } from 'src/components/reports/PanelLoadingSkeletons';
import GraphCanvas, {
  type GraphView,
  INITIAL_VIEW,
} from 'src/components/reports/graph/GraphCanvas';
import {
  extractGraphData,
  normalizeGraphData,
} from 'src/components/reports/graph/graphData';
import { fontFamilyMono } from 'src/theme/typography';

interface GraphSettings {
  node_label?: string;
  node_color_by?: string;
}

/** A tab about the query rather than its result, kept whatever the result is. */
export interface HistoryTab {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  content: React.ReactNode;
}

interface CypherGraphProps {
  historyTab?: HistoryTab;
  cypher?: string;
  params?: Record<string, unknown>;
  caption?: string;
  graphSettings?: GraphSettings;
  needInputs?: string[];
  reportQueryToken?: string;
  queryHistoryId?: string;
  /** The console query an ad-hoc run is recorded under. */
  queryThreadId?: string;
  /** Called after a query completes successfully (results received). */
  onQueryComplete?: (historyId: string | null) => void;
  /** When true, the card fills 100% of its parent height instead of using a fixed 450px canvas. */
  fillHeight?: boolean;
  refreshKey?: number;
  onTokenExpired?: () => void;
}

// ─── Main component ───────────────────────────────────────────────────────────

function CypherGraph({
  cypher,
  params,
  caption,
  graphSettings,
  needInputs,
  reportQueryToken,
  queryHistoryId,
  queryThreadId,
  historyTab,
  onQueryComplete,
  fillHeight = false,
  refreshKey,
  onTokenExpired,
}: CypherGraphProps) {
  const [runAdhocQuery, adhocState] = useLazyCypherQuery(
    queryHistoryId ? undefined : cypher,
    queryHistoryId ? undefined : reportQueryToken,
  );
  const [runHistoryQuery, historyQueryState] = useLazyHistoryQuery();

  const activeState = queryHistoryId ? historyQueryState : adhocState;
  const { loading, error, records, warnings, queryErrors, tokenExpired } =
    activeState;
  const completedHistoryId = activeState.historyId;

  // Call onQueryComplete once after each successful query (loading → false with records).
  const prevLoadingRef = useRef(false);
  useEffect(() => {
    if (
      prevLoadingRef.current &&
      !loading &&
      records !== undefined &&
      onQueryComplete
    ) {
      onQueryComplete(completedHistoryId);
    }
    prevLoadingRef.current = loading;
  }, [loading, records, onQueryComplete, completedHistoryId]);

  // The view and tab preference belong to the query they were made against:
  // a new query drops them by being read past, rather than through an effect
  // that clears them one render after the new results are on screen.
  const querySignature = `${cypher ?? ''}\u0000${queryHistoryId ?? ''}`;
  const [kept, setKept] = useState<{
    query: string;
    view: GraphView;
    tab: 'graph' | 'table' | 'raw' | null;
  }>({ query: querySignature, view: INITIAL_VIEW, tab: null });
  const current =
    kept.query === querySignature
      ? kept
      : { query: querySignature, view: INITIAL_VIEW, tab: null };
  const preferredTab = current.tab;
  const updateKept = (
    change: (previous: typeof kept) => Partial<typeof kept>,
  ) =>
    setKept((previous) => {
      const base =
        previous.query === querySignature
          ? previous
          : { query: querySignature, view: INITIAL_VIEW, tab: null };
      return { ...base, ...change(base) };
    });
  const setPreferredTab = (tab: 'graph' | 'table' | 'raw') =>
    updateKept(() => ({ tab }));
  const updateView = (change: Partial<GraphView>) =>
    updateKept(({ view }) => ({ view: { ...view, ...change } }));

  const nodeLabelKey = graphSettings?.node_label ?? 'label';
  const nodeColorByKey = graphSettings?.node_color_by ?? 'group';

  // Extract graph data from query results, supporting both explicit-graph and path formats.
  const graphData = useMemo(
    () =>
      normalizeGraphData(
        records ? extractGraphData(records, nodeLabelKey) : null,
      ),
    [records, nodeLabelKey],
  );
  // Determine which tabs are available based on the current results.
  const availableTabs = useMemo<('graph' | 'table' | 'raw')[]>(() => {
    if (!records || records.length === 0) return [];
    const tabs: ('graph' | 'table' | 'raw')[] = [];
    if (graphData && graphData.nodes.length > 0) tabs.push('graph');
    tabs.push('table');
    tabs.push('raw');
    return tabs;
  }, [records, graphData]);

  // Active tab: user preference if still valid, otherwise first available.
  const activeTab =
    preferredTab && availableTabs.includes(preferredTab)
      ? preferredTab
      : (availableTabs[0] ?? 'table');

  const runAdhocQueryRef = useRef(runAdhocQuery);
  runAdhocQueryRef.current = runAdhocQuery;
  const runHistoryQueryRef = useRef(runHistoryQuery);
  runHistoryQueryRef.current = runHistoryQuery;
  const queryThreadIdRef = useRef(queryThreadId);
  queryThreadIdRef.current = queryThreadId;
  const needInputsRef = useRef(needInputs);
  needInputsRef.current = needInputs;

  useEffect(() => {
    if (queryHistoryId) {
      runHistoryQueryRef.current(queryHistoryId);
    } else if (!needInputsRef.current?.length) {
      runAdhocQueryRef.current(params, {
        force: (refreshKey ?? 0) > 0,
        threadId: queryThreadIdRef.current,
      });
    }
  }, [cypher, params, refreshKey, queryHistoryId]);

  useEffect(() => {
    if (tokenExpired) {
      onTokenExpired?.();
    }
  }, [tokenExpired, onTokenExpired]);

  const header = (
    <>
      {/* Header row: tabs left, caption right. In a narrow panel the caption
          takes its own line above the tabs rather than running into them. */}
      <Box
        sx={{
          display: 'flex',
          alignItems: 'center',
          flexShrink: 0,
          flexWrap: 'wrap',
          pl: 2,
        }}
      >
        <Tabs
          value={
            historyTab?.open
              ? 'history'
              : availableTabs.length
                ? activeTab
                : 'result'
          }
          onChange={(
            _,
            v: 'graph' | 'table' | 'raw' | 'result' | 'history',
          ) => {
            historyTab?.onOpenChange(v === 'history');
            if (v !== 'history' && v !== 'result') setPreferredTab(v);
          }}
          textColor="primary"
          indicatorColor="primary"
          sx={{ minHeight: 48, '& .MuiTab-root': { minHeight: 48 } }}
        >
          {availableTabs.includes('graph') && (
            <Tab label="Graph" value="graph" />
          )}
          {availableTabs.includes('table') && (
            <Tab label="Table" value="table" />
          )}
          {availableTabs.includes('raw') && <Tab label="Raw" value="raw" />}
          {/* Stands in for the others when there is nothing to show in them. */}
          {historyTab && availableTabs.length === 0 && (
            <Tab label="Result" value="result" />
          )}
          {historyTab && <Tab label="History" value="history" />}
        </Tabs>
        {caption && (
          <Typography
            variant="subtitle1"
            component="h3"
            title={caption}
            sx={{
              color: 'text.secondary',
              minWidth: 0,
              ml: 'auto',
              overflow: 'hidden',
              pl: 2,
              pr: 2,
              textOverflow: 'ellipsis',
              whiteSpace: 'nowrap',
              '@container (max-width: 560px)': {
                order: -1,
                ml: 0,
                pl: 0,
                pt: 1.25,
                whiteSpace: 'normal',
                width: '100%',
              },
            }}
          >
            {caption}
          </Typography>
        )}
      </Box>
      <Divider sx={{ flexShrink: 0 }} />
    </>
  );
  const cardSx = {
    // The header lays out against the panel's own width, not the screen's.
    containerType: 'inline-size',
    ...(fillHeight
      ? { height: '100%', display: 'flex', flexDirection: 'column' }
      : {}),
  } as const;

  if (historyTab?.open) {
    return (
      <Card sx={cardSx}>
        {header}
        <Box sx={{ flex: 1, minHeight: 0 }}>{historyTab.content}</Box>
      </Card>
    );
  }

  /** Keeps the tabs over a state with no result, when there is a history. */
  const underTabs = (state: React.ReactElement) =>
    historyTab ? (
      <Card sx={cardSx}>
        {header}
        <Box
          sx={{
            flex: 1,
            minHeight: 0,
            overflow: 'auto',
            '& > .MuiCard-root': { border: 0, boxShadow: 'none' },
            '& > .MuiTypography-root': { p: 2 },
          }}
        >
          {state}
        </Box>
      </Card>
    ) : (
      state
    );

  // ── Error / loading states ────────────────────────────────────────────────

  if (cypher === undefined && !queryHistoryId) {
    return (
      <Card>
        {caption && (
          <Grid
            container
            spacing={0}
            sx={{ flexDirection: 'column', alignItems: 'center' }}
          >
            <CardHeader
              title={caption}
              slotProps={{ title: { component: 'h3' } }}
            />
          </Grid>
        )}
        <Grid
          container
          spacing={0}
          sx={{ flexDirection: 'column', alignItems: 'center' }}
        >
          <CardContent>
            <Error />
            <Typography variant="body2">Missing cypher query</Typography>
          </CardContent>
        </Grid>
      </Card>
    );
  }

  if (needInputs !== undefined && needInputs.length > 0) {
    return (
      <Card>
        {caption && (
          <Grid
            container
            spacing={0}
            sx={{ flexDirection: 'column', alignItems: 'center' }}
          >
            <CardHeader
              title={caption}
              slotProps={{ title: { component: 'h3' } }}
            />
          </Grid>
        )}
        <Grid
          container
          spacing={0}
          sx={{ flexDirection: 'column', alignItems: 'center' }}
        >
          <CardContent>
            <Typography variant="body2" align="center">
              (Set {needInputs.join(', ')})
            </Typography>
          </CardContent>
        </Grid>
      </Card>
    );
  }

  if (error) {
    return underTabs(
      <Typography variant="body2">
        Failed to load requested data, please reload.
      </Typography>,
    );
  }

  if (queryErrors.length > 0) {
    return underTabs(
      <Card>
        {caption && (
          <Grid
            container
            sx={{ flexDirection: 'column', alignItems: 'center' }}
          >
            <CardHeader
              title={caption}
              slotProps={{ title: { component: 'h3' } }}
            />
          </Grid>
        )}
        <QueryValidationBadge errors={queryErrors} warnings={warnings} />
        <Grid
          container
          spacing={0}
          sx={{ flexDirection: 'column', alignItems: 'center' }}
        >
          <CardContent>
            <Typography variant="h4" component="p" align="center">
              N/A
            </Typography>
            <Typography variant="body2" align="center">
              Query failed
            </Typography>
          </CardContent>
        </Grid>
      </Card>,
    );
  }

  if (loading || records === undefined) {
    return <GraphPanelSkeleton caption={caption} fillHeight={fillHeight} />;
  }

  if (records.length === 0) {
    return underTabs(
      <Card>
        {caption && (
          <Grid
            container
            spacing={0}
            sx={{ flexDirection: 'column', alignItems: 'center' }}
          >
            <CardHeader
              title={caption}
              slotProps={{ title: { component: 'h3' } }}
            />
          </Grid>
        )}
        <CardContent>
          <Box
            sx={{ display: 'flex', alignItems: 'flex-start', gap: 1, mb: 2 }}
          >
            <Error
              color="warning"
              fontSize="small"
              sx={{ mt: '2px', flexShrink: 0 }}
            />
            <Typography variant="body2">
              The query returned no results. If this is unexpected, check that
              the query returns graph data and that the MATCH clause finds data.
            </Typography>
          </Box>
          <Typography
            variant="caption"
            color="text.secondary"
            sx={{ display: 'block' }}
            gutterBottom
          >
            Supported return formats
          </Typography>
          <Box
            sx={{
              bgcolor: 'action.hover',
              border: 1,
              borderColor: 'divider',
              borderRadius: 1,
              p: 1,
              fontFamily: fontFamilyMono,
              fontSize: 12,
              whiteSpace: 'pre',
            }}
          >
            {[
              '// Option 1: explicit graph map',
              'RETURN {',
              '  nodes: [{ id, label, group, ...props }],',
              '  links: [{ source: <node id>, target: <node id>, type }]',
              '}',
              '',
              '// Option 2: RETURN path',
              'MATCH path = (a)-[*]->(b)',
              'RETURN path',
            ].join('\n')}
          </Box>
        </CardContent>
      </Card>,
    );
  }

  const contentFlex = fillHeight
    ? {
        flex: 1,
        minHeight: 0,
        display: 'flex',
        flexDirection: 'column' as const,
      }
    : {};

  return (
    <Card sx={cardSx}>
      {header}
      <QueryValidationBadge errors={queryErrors} warnings={warnings} />

      {/* Content area — flex-fills parent when fillHeight */}
      <Box sx={contentFlex}>
        {/* ── Table tab ─────────────────────────────────────────────── */}
        {activeTab === 'table' && (
          <CypherTable
            cypher={cypher}
            params={params}
            needInputs={needInputs}
            height={fillHeight ? '100%' : '400px'}
            reportQueryToken={reportQueryToken}
            preloadedRecords={records}
            embedded
          />
        )}

        {/* ── Raw tab ───────────────────────────────────────────────── */}
        {activeTab === 'raw' && (
          <Box
            sx={{
              ...(fillHeight ? { flex: 1, minHeight: 0 } : { height: 450 }),
              overflow: 'auto',
              p: 2,
              fontFamily: fontFamilyMono,
              fontSize: 12,
              bgcolor: 'action.hover',
              whiteSpace: 'pre',
            }}
          >
            {JSON.stringify(records, null, 2)}
          </Box>
        )}

        {/* ── Graph tab ─────────────────────────────────────────────── */}
        {activeTab === 'graph' && graphData && (
          <GraphCanvas
            key={querySignature}
            graph={graphData}
            nodeLabelKey={nodeLabelKey}
            nodeColorByKey={nodeColorByKey}
            fillHeight={fillHeight}
            view={current.view}
            onViewChange={updateView}
          />
        )}
      </Box>
    </Card>
  );
}

export default memo(CypherGraph);
