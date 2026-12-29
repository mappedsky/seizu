import { Fragment, useEffect, useRef } from 'react';
import {
  Alert,
  Box,
  Button,
  List,
  ListItem,
  ListItemButton,
  ListSubheader,
  Typography,
} from '@mui/material';
import ConstellationSpinner from 'src/components/ConstellationSpinner';
import { RunBullet, RunQuery } from 'src/components/QueryRun';
import { QueryHistoryItem, useAllRuns } from 'src/hooks/useQueryHistory';
import { cardCover } from 'src/theme/surfaces';
import { dayGroup, shortTime } from 'src/utils/historyDates';

interface QueryRunHistoryProps {
  threadId: string;
  /** The run the console is showing: marked, and loaded however old it is. */
  activeHistoryId?: string | null;
  onSelect: (item: QueryHistoryItem) => void;
}

/** Every run of one query, newest first, each marking what it changed. */
export default function QueryRunHistory({
  threadId,
  activeHistoryId,
  onSelect,
}: QueryRunHistoryProps) {
  const { items, older, loading, failed, loadMore } = useAllRuns(threadId);
  const first = older === null;
  const hasMore = older !== 0;
  // The oldest loaded run waits for the one before it, to show what it changed.
  const shown = hasMore ? items.slice(0, -1) : items;
  const found =
    !activeHistoryId ||
    shown.some((item) => item.history_id === activeHistoryId);

  // The first page, then as far back as the run on screen.
  useEffect(() => {
    if (!loading && !failed && (first || (hasMore && !found))) loadMore();
  }, [loading, failed, first, hasMore, found, items.length, loadMore]);

  const activeRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (found) activeRef.current?.scrollIntoView?.({ block: 'nearest' });
  }, [found]);

  if (!first && items.length === 0) {
    return (
      <Typography variant="body2" sx={{ color: 'text.secondary', p: 2 }}>
        No runs recorded yet. A query you wrote is recorded once it runs.
      </Typography>
    );
  }

  return (
    <Box sx={{ height: '100%', overflow: 'auto', pb: 1 }}>
      <List disablePadding aria-label="Runs of this query">
        {shown.map((item, index) => {
          const group = dayGroup(item.executed_at);
          const current = item.history_id === activeHistoryId;
          return (
            <Fragment key={item.history_id}>
              {(index === 0 ||
                dayGroup(shown[index - 1].executed_at) !== group) && (
                <ListSubheader
                  sx={{
                    bgcolor: cardCover,
                    color: 'text.secondary',
                    fontSize: 12,
                    fontWeight: 600,
                    lineHeight: 1.5,
                    pb: 0.75,
                    pt: 1.75,
                    px: 2,
                  }}
                >
                  {group}
                </ListSubheader>
              )}
              <ListItem disablePadding>
                <ListItemButton
                  ref={current ? activeRef : undefined}
                  selected={current}
                  aria-current={current ? 'true' : undefined}
                  onClick={() => onSelect(item)}
                  sx={{
                    alignItems: 'flex-start',
                    columnGap: 1.5,
                    display: 'grid',
                    gridTemplateColumns: '12px minmax(0, 1fr) auto',
                    px: 2,
                    py: 1,
                    // Clear of the sticky heading when scrolled to.
                    scrollMarginTop: 48,
                  }}
                >
                  <RunBullet
                    asked={Boolean(item.prompt)}
                    current={current}
                    sx={{ mt: '4px' }}
                  />
                  <Box sx={{ maxWidth: '110ch', minWidth: 0 }}>
                    {item.prompt && (
                      <Typography
                        variant="body2"
                        sx={{ mb: 0.25, overflowWrap: 'anywhere' }}
                      >
                        {item.prompt}
                      </Typography>
                    )}
                    <RunQuery
                      item={item}
                      previous={items[index + 1]}
                      inContext
                      lines={12}
                      fontSize={12}
                    />
                  </Box>
                  <Typography
                    variant="caption"
                    title={new Date(item.executed_at).toLocaleString()}
                    sx={{
                      color: 'text.secondary',
                      fontVariantNumeric: 'tabular-nums',
                      whiteSpace: 'nowrap',
                    }}
                  >
                    {shortTime(item.executed_at, { under: group })}
                  </Typography>
                </ListItemButton>
              </ListItem>
            </Fragment>
          );
        })}
      </List>
      {failed && (
        <Alert
          severity="error"
          action={
            <Button color="inherit" size="small" onClick={loadMore}>
              Try again
            </Button>
          }
          sx={{ m: 2 }}
        >
          Failed to load history
        </Alert>
      )}
      {loading && (
        <Box sx={{ display: 'flex', justifyContent: 'center', py: 2 }}>
          <ConstellationSpinner size={24} />
        </Box>
      )}
      {!loading && !failed && !first && hasMore && (
        <Box sx={{ pl: 4, pt: 0.5 }}>
          <Button
            size="small"
            onClick={loadMore}
            sx={{ textTransform: 'none' }}
          >
            Show older runs ({older + items.length - shown.length})
          </Button>
        </Box>
      )}
    </Box>
  );
}
