import { Fragment, useEffect, useMemo, useState } from 'react';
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
import { alpha } from '@mui/material/styles';
import ConstellationSpinner from 'src/components/ConstellationSpinner';
import RowMenu from 'src/components/RowMenu';
import AutoAwesome from '@mui/icons-material/AutoAwesome';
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
import { diffQueries, type QueryChange } from 'src/utils/queryDiff';

const PER_PAGE = 20;
/** The longest title the server accepts. */
const TITLE_MAX_LENGTH = 200;

/** The column holding a query's arrow; its name starts where this ends. */
const ARROW_WIDTH = 32;
/** Where a run's text starts: a level in from the query's name. */
const RUN_INDENT = 48;

function clampLines(lines: number) {
  return {
    display: '-webkit-box',
    overflow: 'hidden',
    overflowWrap: 'anywhere',
    WebkitBoxOrient: 'vertical',
    WebkitLineClamp: lines,
  } as const;
}

interface QueryConsoleHistoryPanelProps {
  onQuerySelect: (item: QueryHistoryItem) => void;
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
                refreshTrigger={refreshTrigger}
                activeHistoryId={activeHistoryId}
              />
            </Fragment>
          );
        })}
      </List>

      <Pages total={data?.total ?? 0} page={page} onChange={setPage} divided />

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
          onQuerySelect={onQuerySelect}
          refreshTrigger={refreshTrigger}
          activeHistoryId={activeHistoryId}
        />
      </Collapse>
    </>
  );
}

const metaSx = {
  color: 'text.secondary',
  fontSize: fontSizeMin,
  fontVariantNumeric: 'tabular-nums',
} as const;

/**
 * A run's list bullet: a graph node, or the sparkle Ask is known by for one
 * generated from a question. The run on screen is amber, its node ringed.
 */
function RunBullet({ asked, current }: { asked: boolean; current: boolean }) {
  const sx = {
    color: current ? 'secondary.main' : 'primary.main',
    height: 12,
    left: RUN_INDENT - 17,
    opacity: current ? 1 : 0.75,
    position: 'absolute',
    top: 8,
    width: 12,
  } as const;
  return asked ? (
    <AutoAwesome aria-label="Generated from a question" sx={sx} />
  ) : (
    <Box component="svg" aria-hidden viewBox="0 0 12 12" sx={sx}>
      {current && (
        <circle
          cx={6}
          cy={6}
          r={5}
          fill="none"
          stroke="currentColor"
          strokeWidth={1.25}
        />
      )}
      <circle cx={6} cy={6} r={2.5} fill="currentColor" />
    </Box>
  );
}

/** The runs of one query, newest first, set into the list below its name. */
function ThreadRuns({
  thread,
  group,
  onQuerySelect,
  refreshTrigger,
  activeHistoryId,
}: {
  thread: QueryHistoryThread;
  group: string;
  onQuerySelect: (item: QueryHistoryItem) => void;
  refreshTrigger?: number;
  activeHistoryId?: string | null;
}) {
  const { error, data, loading, authReady, fetchHistory } = useQueryHistory(
    thread.thread_id,
  );
  const [page, setPage] = usePickedPage(refreshTrigger);

  useEffect(() => {
    if (!authReady) return;
    fetchHistory(page, PER_PAGE);
  }, [authReady, fetchHistory, page, refreshTrigger]);

  if (error) return <LoadError />;
  if (loading && !data) return <Loading />;

  const items = data?.items ?? [];
  const total = data?.total ?? 0;
  return (
    <Box
      sx={{
        bgcolor: 'action.hover',
        mb: 0.5,
        py: 0.5,
      }}
    >
      <List dense disablePadding aria-label={`Runs of ${thread.title}`}>
        {items.map((item, index) => (
          <RunRow
            key={item.history_id}
            item={item}
            previous={items[index + 1]}
            group={group}
            current={item.history_id === activeHistoryId}
            onSelect={() => onQuerySelect(item)}
          />
        ))}
      </List>
      <Pages total={total} page={page} onChange={setPage} />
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
  /** The run before this one, when it is on the same page. */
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
          <RunBullet asked={Boolean(item.prompt)} current={current} />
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
          <RunQuery item={item} previous={previous} />
          <Typography variant="caption" sx={metaSx}>
            {shortTime(item.executed_at, { under: group })}
          </Typography>
        </ListItemButton>
      </Tooltip>
    </ListItem>
  );
}

/** What a run changed in the query, or all of it when there is no telling. */
function RunQuery({
  item,
  previous,
}: {
  item: QueryHistoryItem;
  previous?: QueryHistoryItem;
}) {
  const changes = useMemo(
    () => (previous ? diffQueries(previous.query, item.query) : null),
    [previous, item.query],
  );
  if (changes?.length === 0) {
    return (
      <Typography
        variant="body2"
        sx={{ color: 'text.secondary', fontSize: 12, lineHeight: 1.45 }}
      >
        Run again, unchanged
      </Typography>
    );
  }
  return (
    <Typography
      variant="body2"
      component="div"
      sx={{
        ...clampLines(3),
        color: changes || item.prompt ? 'text.secondary' : 'text.primary',
        fontFamily: fontFamilyMono,
        fontSize: 11,
        lineHeight: 1.5,
        '& ins': {
          bgcolor: (theme) => alpha(theme.palette.success.main, 0.18),
          borderRadius: 0.5,
          color: 'text.primary',
          fontWeight: 500,
          textDecoration: 'none',
        },
      }}
    >
      {changes ? <Changes changes={changes} /> : item.query}
    </Typography>
  );
}

function Changes({ changes }: { changes: QueryChange[] }) {
  return changes.map((change, index) => {
    const Tag =
      change.kind === 'added'
        ? 'ins'
        : change.kind === 'removed'
          ? 'del'
          : 'span';
    // eslint-disable-next-line @eslint-react/no-array-index-key -- a fixed list: position is all that tells two changes apart
    return <Tag key={index}>{change.text}</Tag>;
  });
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
  divided = false,
}: {
  total: number;
  page: number;
  onChange: (page: number) => void;
  divided?: boolean;
}) {
  const count = Math.ceil(total / PER_PAGE);
  if (count <= 1) return null;
  return (
    <Box
      sx={{
        px: 1,
        py: 0.5,
        borderTop: divided ? 1 : 0,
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
