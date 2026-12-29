import { Fragment, useEffect, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Collapse,
  Dialog,
  DialogActions,
  DialogContent,
  DialogTitle,
  IconButton,
  List,
  ListItem,
  ListItemButton,
  ListSubheader,
  Pagination,
  TextField,
  Tooltip,
  Typography,
} from '@mui/material';
import ConstellationSpinner from 'src/components/ConstellationSpinner';
import {
  Changes,
  RunBullet,
  RunQuery,
  clampLines,
} from 'src/components/QueryRun';
import RowMenu from 'src/components/RowMenu';
import ChevronRight from '@mui/icons-material/ChevronRight';
import EditIcon from '@mui/icons-material/Edit';
import ErrorIcon from '@mui/icons-material/Error';
import {
  useQueryHistory,
  useQueryThreads,
  useRenameQueryThread,
  QueryHistoryItem,
  QueryHistoryThread,
} from 'src/hooks/useQueryHistory';
import { fontFamilyMono, fontSizeMin } from 'src/theme/typography';
import { dayGroup, shortTime } from 'src/utils/historyDates';
import { diffQueries } from 'src/utils/queryDiff';

const PER_PAGE = 20;
/** How many runs a query shows here; the rest are in the History tab. */
const RUNS_SHOWN = 5;
/** The longest title the server accepts. */
const TITLE_MAX_LENGTH = 200;

/** The column holding a query's arrow; its name starts where this ends. */
const ARROW_WIDTH = 32;
/** Where a run's text starts: a level in from the query's name. */
const RUN_INDENT = 48;

interface QueryConsoleHistoryPanelProps {
  onQuerySelect: (item: QueryHistoryItem) => void;
  /** Show every run of a query, in the console's History tab. */
  onShowRuns: (thread: QueryHistoryThread) => void;
  refreshTrigger?: number;
  /** The query the console is on: marked, and opened to show its runs. */
  activeThreadId?: string;
  /** The run the console is showing. */
  activeHistoryId?: string | null;
}

/**
 * The page the user picked, remembered with the refresh it was picked under: a
 * completed query is a new history, so it starts at page one by being read
 * past rather than by a second effect resetting the first's.
 */
function usePickedPage(
  trigger: number | undefined,
): [number, (next: number) => void] {
  const [picked, setPicked] = useState({ trigger, page: 1 });
  return [
    picked.trigger === trigger ? picked.page : 1,
    (page) => setPicked({ trigger, page }),
  ];
}

/** The user's queries, each opening to the history of its own runs. */
export default function QueryConsoleHistoryPanel({
  onQuerySelect,
  onShowRuns,
  refreshTrigger,
  activeThreadId,
  activeHistoryId,
}: QueryConsoleHistoryPanelProps) {
  const { error, data, loading, authReady, fetchThreads } = useQueryThreads();
  const [page, setPage] = usePickedPage(refreshTrigger);
  // Which query is open: the one the console is on, until the user opens or
  // closes one. Moving to another query supersedes that choice.
  const [toggled, setToggled] = useState<{
    active?: string;
    open: string | null;
  } | null>(null);
  const openThreadId =
    toggled && toggled.active === activeThreadId
      ? toggled.open
      : (activeThreadId ?? null);
  const [renaming, setRenaming] = useState<QueryHistoryThread | null>(null);

  useEffect(() => {
    if (!authReady) return;
    fetchThreads(page, PER_PAGE);
  }, [authReady, fetchThreads, page, refreshTrigger]);

  if (error) return <LoadError />;
  // Only the first load: a refresh keeps the list, and what is open in it.
  if (loading && !data) return <Loading />;

  const threads = data?.items ?? [];
  if (threads.length === 0) {
    return (
      <Box sx={{ px: 1.5, pt: 2 }}>
        <Typography variant="caption" sx={{ color: 'text.secondary' }}>
          No history yet. Run a query to get started. Edits you run are kept
          with it, so you can go back to any version.
        </Typography>
      </Box>
    );
  }

  return (
    <Box
      sx={{
        display: 'flex',
        flexDirection: 'column',
        height: '100%',
        minHeight: 0,
      }}
    >
      <List dense disablePadding sx={{ flex: 1, overflow: 'auto' }}>
        {threads.map((thread, index) => {
          const group = dayGroup(thread.updated_at);
          const startsGroup =
            index === 0 || dayGroup(threads[index - 1].updated_at) !== group;
          return (
            <Fragment key={thread.thread_id}>
              {startsGroup && (
                <ListSubheader
                  sx={{
                    bgcolor: 'background.default',
                    color: 'text.secondary',
                    fontSize: 12,
                    fontWeight: 600,
                    lineHeight: 1.5,
                    pb: 0.5,
                    pt: index === 0 ? 1.25 : 2,
                    px: 1.5,
                    // Over the arrows scrolling beneath it.
                    zIndex: 2,
                  }}
                >
                  {group}
                </ListSubheader>
              )}
              <ThreadRow
                thread={thread}
                group={group}
                active={thread.thread_id === activeThreadId}
                open={thread.thread_id === openThreadId}
                onToggle={() =>
                  setToggled({
                    active: activeThreadId,
                    open:
                      thread.thread_id === openThreadId
                        ? null
                        : thread.thread_id,
                  })
                }
                onRename={() => setRenaming(thread)}
                onQuerySelect={onQuerySelect}
                onShowRuns={() => onShowRuns(thread)}
                refreshTrigger={refreshTrigger}
                activeHistoryId={activeHistoryId}
              />
            </Fragment>
          );
        })}
      </List>

      <Pages total={data?.total ?? 0} page={page} onChange={setPage} />

      {renaming && (
        <RenameDialog
          thread={renaming}
          onClose={() => setRenaming(null)}
          onRenamed={() => {
            setRenaming(null);
            fetchThreads(page, PER_PAGE);
          }}
        />
      )}
    </Box>
  );
}

function ThreadRow({
  thread,
  group,
  active,
  open,
  onToggle,
  onRename,
  onQuerySelect,
  onShowRuns,
  refreshTrigger,
  activeHistoryId,
}: {
  thread: QueryHistoryThread;
  /** The day heading the row is under. */
  group: string;
  active: boolean;
  open: boolean;
  onToggle: () => void;
  onRename: () => void;
  onQuerySelect: (item: QueryHistoryItem) => void;
  onShowRuns: () => void;
  refreshTrigger?: number;
  activeHistoryId?: string | null;
}) {
  // One run has no progression to open: the row is that run.
  const single = thread.entry_count === 1;
  const expanded = open && !single;
  return (
    <>
      <ListItem
        disablePadding
        sx={{
          // The row menu appears on the row being pointed at or focused, and
          // stays while it is open. Devices without hover show it always.
          '& .MuiListItemSecondaryAction-root': {
            opacity: 0,
            right: 4,
            transition: 'opacity 120ms ease',
          },
          '&:hover .MuiListItemSecondaryAction-root, &:focus-within .MuiListItemSecondaryAction-root, & .MuiListItemSecondaryAction-root:has([aria-expanded="true"])':
            { opacity: 1 },
          '@media (hover: none)': {
            '& .MuiListItemSecondaryAction-root': { opacity: 1 },
          },
        }}
        secondaryAction={
          <RowMenu
            label={`Actions for ${thread.title}`}
            menuMinWidth={140}
            actions={[
              {
                key: 'rename',
                label: 'Rename',
                icon: <EditIcon fontSize="small" />,
                onClick: onRename,
              },
            ]}
          />
        }
      >
        {!single && (
          <IconButton
            size="small"
            aria-label={`${open ? 'Hide' : 'Show'} runs of ${thread.title}`}
            aria-expanded={open}
            onClick={onToggle}
            // Laid over the row, which is clickable across its whole width.
            sx={{
              height: 28,
              left: 2,
              p: 0,
              position: 'absolute',
              top: 4,
              width: 28,
              zIndex: 1,
            }}
          >
            <ChevronRight
              sx={{
                fontSize: 18,
                transform: open ? 'rotate(90deg)' : 'none',
                transition: 'transform 160ms ease-out',
                '@media (prefers-reduced-motion: reduce)': {
                  transition: 'none',
                },
              }}
            />
          </IconButton>
        )}
        <Tooltip
          title={
            <QueryTooltip
              title={thread.title}
              item={thread.latest}
              at={thread.updated_at}
            />
          }
          placement="right"
        >
          <ListItemButton
            // While its runs are showing, the one on screen is marked instead.
            selected={active && !expanded}
            aria-current={active ? 'true' : undefined}
            onClick={() => onQuerySelect(thread.latest)}
            sx={{
              alignItems: 'flex-start',
              flexDirection: 'column',
              minWidth: 0,
              pl: `${ARROW_WIDTH}px`,
              pr: 4.5,
              py: 1,
            }}
          >
            <Typography
              variant="body2"
              sx={{
                ...clampLines(2),
                fontSize: 13,
                fontWeight: active ? 600 : 500,
                lineHeight: 1.4,
              }}
            >
              {thread.title}
            </Typography>
            <Typography
              variant="caption"
              noWrap
              sx={{ ...metaSx, width: '100%' }}
            >
              {!single && `${thread.entry_count} runs · `}
              {shortTime(thread.updated_at, { under: group })}
            </Typography>
          </ListItemButton>
        </Tooltip>
      </ListItem>
      <Collapse component="li" in={expanded} timeout="auto" unmountOnExit>
        <ThreadRuns
          thread={thread}
          group={group}
          active={active}
          onQuerySelect={onQuerySelect}
          onShowRuns={onShowRuns}
          refreshTrigger={refreshTrigger}
          activeHistoryId={activeHistoryId}
        />
      </Collapse>
    </>
  );
}

/** Beside a run's first line, in the indent. */
const bulletSx = {
  left: RUN_INDENT - 17,
  position: 'absolute',
  top: 8,
} as const;

const metaSx = {
  color: 'text.secondary',
  fontSize: fontSizeMin,
  fontVariantNumeric: 'tabular-nums',
} as const;

/** The latest runs of one query, newest first, set into the list below its name. */
function ThreadRuns({
  thread,
  group,
  active,
  onQuerySelect,
  onShowRuns,
  refreshTrigger,
  activeHistoryId,
}: {
  thread: QueryHistoryThread;
  group: string;
  active: boolean;
  onQuerySelect: (item: QueryHistoryItem) => void;
  onShowRuns: () => void;
  refreshTrigger?: number;
  activeHistoryId?: string | null;
}) {
  const { error, data, loading, authReady, fetchHistory } = useQueryHistory(
    thread.thread_id,
  );

  useEffect(() => {
    if (!authReady) return;
    // One more than is shown, for what the last one changed.
    fetchHistory(1, RUNS_SHOWN + 1);
  }, [authReady, fetchHistory, refreshTrigger]);

  if (error) return <LoadError />;
  if (loading && !data) return <Loading />;

  const items = data?.items ?? [];
  const shown = items.slice(0, RUNS_SHOWN);
  const total = data?.total ?? 0;
  // Ids sort by time, so one below the last shown is a run further back.
  const activeIsOlder =
    active &&
    Boolean(activeHistoryId) &&
    total > shown.length &&
    activeHistoryId! < shown[shown.length - 1].history_id;
  return (
    <Box
      sx={{
        bgcolor: 'action.hover',
        mb: 0.5,
        py: 0.5,
      }}
    >
      <List dense disablePadding aria-label={`Runs of ${thread.title}`}>
        {shown.map((item, index) => (
          <RunRow
            key={item.history_id}
            item={item}
            previous={items[index + 1]}
            group={group}
            current={item.history_id === activeHistoryId}
            onSelect={() => onQuerySelect(item)}
          />
        ))}
        {total > shown.length && (
          <ListItem disablePadding>
            <ListItemButton
              selected={activeIsOlder}
              onClick={onShowRuns}
              sx={{
                color: 'primary.main',
                fontSize: 12,
                fontWeight: 500,
                pl: `${RUN_INDENT}px`,
                pr: 1.25,
                py: 0.75,
              }}
            >
              {activeIsOlder && (
                <RunBullet asked={false} current sx={bulletSx} />
              )}
              <Box component="span">
                All {total} runs
                {activeIsOlder && (
                  <Box
                    component="span"
                    sx={{ ...metaSx, display: 'block', fontWeight: 400 }}
                  >
                    An older run is open
                  </Box>
                )}
              </Box>
            </ListItemButton>
          </ListItem>
        )}
      </List>
    </Box>
  );
}

function RunRow({
  item,
  previous,
  group,
  current,
  onSelect,
}: {
  item: QueryHistoryItem;
  /** The run before this one, when there is one. */
  previous?: QueryHistoryItem;
  group: string;
  current: boolean;
  onSelect: () => void;
}) {
  return (
    <ListItem disablePadding>
      <Tooltip
        title={
          <QueryTooltip
            title={item.prompt}
            item={item}
            previous={previous}
            at={item.executed_at}
          />
        }
        placement="right"
      >
        <ListItemButton
          selected={current}
          aria-current={current ? 'true' : undefined}
          onClick={onSelect}
          sx={{
            alignItems: 'flex-start',
            flexDirection: 'column',
            minWidth: 0,
            pl: `${RUN_INDENT}px`,
            pr: 1.25,
            py: 0.625,
          }}
        >
          <RunBullet
            asked={Boolean(item.prompt)}
            current={current}
            sx={bulletSx}
          />
          {item.prompt && (
            <Typography
              variant="body2"
              sx={{
                ...clampLines(2),
                fontSize: 12,
                lineHeight: 1.45,
                mb: 0.25,
              }}
            >
              {item.prompt}
            </Typography>
          )}
          <RunQuery item={item} previous={previous} lines={3} fontSize={11} />
          <Typography variant="caption" sx={metaSx}>
            {shortTime(item.executed_at, { under: group })}
          </Typography>
        </ListItemButton>
      </Tooltip>
    </ListItem>
  );
}

function RenameDialog({
  thread,
  onClose,
  onRenamed,
}: {
  thread: QueryHistoryThread;
  onClose: () => void;
  onRenamed: () => void;
}) {
  const renameThread = useRenameQueryThread();
  const [title, setTitle] = useState(thread.title);
  const [saving, setSaving] = useState(false);
  const [failed, setFailed] = useState(false);

  const handleConfirm = async () => {
    if (!title.trim() || saving) return;
    setSaving(true);
    setFailed(false);
    try {
      await renameThread(thread.thread_id, title.trim());
      onRenamed();
    } catch {
      setFailed(true);
      setSaving(false);
    }
  };

  return (
    <Dialog open onClose={onClose} maxWidth="xs" fullWidth>
      <DialogTitle>Rename query</DialogTitle>
      <DialogContent>
        {failed && (
          <Alert severity="error" sx={{ mt: 1 }}>
            Failed to rename query. Please try again.
          </Alert>
        )}
        <TextField
          autoFocus
          fullWidth
          label="Query name"
          value={title}
          onChange={(event) => setTitle(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') void handleConfirm();
          }}
          slotProps={{ htmlInput: { maxLength: TITLE_MAX_LENGTH } }}
          sx={{ mt: 1 }}
        />
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose} disabled={saving}>
          Cancel
        </Button>
        <Button
          variant="contained"
          disabled={!title.trim() || saving}
          onClick={() => void handleConfirm()}
        >
          {saving ? <ConstellationSpinner size={20} /> : 'Rename'}
        </Button>
      </DialogActions>
    </Dialog>
  );
}

/** A run in full, with what it changed marked when `previous` is given. */
function QueryTooltip({
  title,
  item,
  previous,
  at,
}: {
  title?: string | null;
  item: QueryHistoryItem;
  previous?: QueryHistoryItem;
  at: string;
}) {
  // Worked out here, so only for the row being pointed at.
  const changes = previous
    ? diffQueries(previous.query, item.query, { whole: true })
    : null;
  return (
    <>
      {title && title !== item.query && (
        <Box component="span" sx={{ display: 'block', mb: 0.5 }}>
          {title}
        </Box>
      )}
      <Box
        component="span"
        sx={{
          display: 'block',
          fontFamily: fontFamilyMono,
          fontSize: 11,
          // A long query scrolls; pointing at the tooltip keeps it open.
          maxHeight: '40vh',
          overflowY: 'auto',
          overflowWrap: 'anywhere',
          whiteSpace: changes ? 'pre-line' : undefined,
          // On the tooltip's own dark ground, in both themes.
          '& ins': {
            bgcolor: 'rgba(255, 255, 255, 0.22)',
            borderRadius: 0.5,
            textDecoration: 'none',
          },
        }}
      >
        {changes ? <Changes changes={changes} /> : item.query}
      </Box>
      <Box component="span" sx={{ display: 'block', mt: 0.5 }}>
        {new Date(at).toLocaleString()}
      </Box>
    </>
  );
}

function Pages({
  total,
  page,
  onChange,
}: {
  total: number;
  page: number;
  onChange: (page: number) => void;
}) {
  const count = Math.ceil(total / PER_PAGE);
  if (count <= 1) return null;
  return (
    <Box
      sx={{
        px: 1,
        py: 0.5,
        borderTop: 1,
        borderColor: 'divider',
        flexShrink: 0,
      }}
    >
      <Pagination
        count={count}
        page={page}
        onChange={(_event, next) => onChange(next)}
        size="small"
        siblingCount={0}
        boundaryCount={1}
      />
    </Box>
  );
}

function Loading() {
  return (
    <Box sx={{ display: 'flex', justifyContent: 'center', py: 2 }}>
      <ConstellationSpinner size={24} />
    </Box>
  );
}

function LoadError() {
  return (
    <Box sx={{ display: 'flex', alignItems: 'center', gap: 1, px: 1.5, py: 1 }}>
      <ErrorIcon fontSize="small" color="error" />
      <Typography variant="caption" color="error">
        Failed to load history
      </Typography>
    </Box>
  );
}
