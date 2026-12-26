import { useId, useState } from 'react';
import { Box, Button, ButtonBase, Typography } from '@mui/material';
import { alpha } from '@mui/material/styles';
import ArrowForwardIcon from '@mui/icons-material/ArrowForward';
import { useStatusTone } from 'src/components/WorkflowStageLanes';
import type {
  WorkflowRunDetail,
  WorkflowRunError,
} from 'src/hooks/useWorkflowsApi';
import { fontFamilyMono } from 'src/theme/typography';
import { internalActivityLabel, runStepKey } from 'src/workflowRunStages';

// Items shown before the reader asks for the rest.
const COLLAPSED_ITEMS = 3;
const MAX_TITLE_CHARS = 160;

const ROW_GRID = {
  display: 'grid',
  gridTemplateColumns: {
    xs: '2.5rem minmax(0, 1fr)',
    sm: '3.5rem minmax(0, 1fr)',
  },
  columnGap: 1.5,
} as const;

function plural(count: number, noun: string): string {
  return `${count.toLocaleString()} ${noun}${count === 1 ? '' : 's'}`;
}

function errorStepKey(error: WorkflowRunError): string | null {
  return error.stage === null || error.activity_position === null
    ? null
    : runStepKey(error.stage, error.activity_position);
}

/**
 * A message as a heading and the text under it, never the same words in both:
 * all of a short message, or the error type a long one starts with.
 */
function splitMessage(message: string | null): [string, string | null] {
  if (!message) return ['Error', null];
  if (message.length <= MAX_TITLE_CHARS && !message.includes('\n'))
    return [message, null];
  const typed = /^([A-Za-z_][\w.]*): ([\s\S]+)$/.exec(message);
  return typed ? [typed[1], typed[2]] : ['Error', message];
}

function Message({ children }: { children: string }) {
  return (
    <Typography
      variant="body2"
      component="div"
      sx={{
        maxHeight: '10em',
        maxWidth: '75ch',
        overflow: 'auto',
        overflowWrap: 'anywhere',
        whiteSpace: 'pre-wrap',
      }}
    >
      {children}
    </Typography>
  );
}

function ErrorGroup({
  error,
  selected,
  onOpen,
}: {
  error: WorkflowRunError;
  selected: boolean;
  onOpen: (stepKey: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const listId = useId();
  const stepKey = errorStepKey(error);
  // An error with neither says nothing the group's own message does not.
  const items = error.items.filter((entry) => entry.item || entry.message);
  const onlyItem = error.count === 1 ? items[0]?.item : null;
  const name = error.reason ?? onlyItem;
  const [title, body] = name
    ? [name, error.message]
    : splitMessage(error.message);
  const shown =
    title === onlyItem
      ? []
      : expanded
        ? items
        : items.slice(0, COLLAPSED_ITEMS);
  const unlisted = error.count - error.items.length;
  const place =
    error.stage === null
      ? error.activity === 'run'
        ? 'Whole run'
        : internalActivityLabel({ activity_type: error.activity })
      : `Stage ${error.stage} · ${error.activity}`;

  const heading = (
    <>
      <Typography
        component="span"
        variant="h4"
        sx={{
          color: 'var(--run-errors-tone)',
          fontVariantNumeric: 'tabular-nums',
          textAlign: 'right',
        }}
      >
        {error.count.toLocaleString()}
      </Typography>
      <Box
        component="span"
        sx={{
          alignItems: 'baseline',
          columnGap: 2,
          display: 'flex',
          flexWrap: 'wrap',
          minWidth: 0,
        }}
      >
        <Typography
          component="span"
          variant="body1"
          sx={{
            fontWeight: 600,
            overflowWrap: 'anywhere',
            flex: '1 1 20rem',
            ...(name && { fontFamily: fontFamilyMono, fontSize: 14 }),
          }}
        >
          {title}
        </Typography>
        <Typography
          component="span"
          variant="body2"
          color="text.secondary"
          sx={{
            alignItems: 'center',
            display: 'inline-flex',
            gap: 0.5,
            ml: { sm: 'auto' },
            overflowWrap: 'anywhere',
          }}
        >
          {place}
          {stepKey && (
            <ArrowForwardIcon aria-hidden="true" sx={{ fontSize: 16 }} />
          )}
        </Typography>
      </Box>
    </>
  );
  const headingSx = {
    ...ROW_GRID,
    alignItems: 'baseline',
    px: 1.5,
    py: 1,
    textAlign: 'left',
    width: '100%',
  } as const;

  return (
    <Box component="li" sx={{ borderTop: 1, borderColor: 'divider', pb: 1.5 }}>
      {stepKey ? (
        <ButtonBase
          aria-current={selected || undefined}
          onClick={() => onOpen(stepKey)}
          sx={{
            ...headingSx,
            '&:hover': { bgcolor: 'action.hover' },
            '&.Mui-focusVisible': {
              outline: '2px solid',
              outlineColor: 'primary.main',
              outlineOffset: -2,
            },
          }}
        >
          {heading}
        </ButtonBase>
      ) : (
        <Box sx={headingSx}>{heading}</Box>
      )}
      <Box sx={{ ...ROW_GRID, px: 1.5 }}>
        <Box sx={{ gridColumn: 2, minWidth: 0 }}>
          {body && <Message>{body}</Message>}
          {shown.length > 0 && (
            <Box
              component="ul"
              id={listId}
              sx={{
                display: 'grid',
                listStyle: 'none',
                m: 0,
                mt: body ? 1 : 0,
                p: 0,
                rowGap: 1,
              }}
            >
              {shown.map((entry, index) => (
                // eslint-disable-next-line @eslint-react/no-array-index-key -- a finished run's errors are positional, and names can repeat
                <li key={index}>
                  {entry.item && (
                    <Typography
                      variant="caption"
                      component="div"
                      sx={{
                        fontFamily: fontFamilyMono,
                        overflowWrap: 'anywhere',
                      }}
                    >
                      {entry.item}
                    </Typography>
                  )}
                  {entry.message && <Message>{entry.message}</Message>}
                </li>
              ))}
            </Box>
          )}
          {items.length > COLLAPSED_ITEMS && (
            <Button
              size="small"
              aria-controls={listId}
              aria-expanded={expanded}
              onClick={() => setExpanded((value) => !value)}
              sx={{ mt: 0.5, ml: -0.625, textTransform: 'none' }}
            >
              {expanded
                ? 'Show fewer'
                : `Show ${items.length - COLLAPSED_ITEMS} more`}
            </Button>
          )}
          {unlisted > 0 && (expanded || items.length <= COLLAPSED_ITEMS) && (
            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
              {plural(unlisted, 'more error')} not listed
            </Typography>
          )}
        </Box>
      </Box>
    </Box>
  );
}

/**
 * Every error of a run, grouped by cause, each opening the step it came from.
 * Renders nothing for a run without errors.
 */
export default function RunErrors({
  detail,
  selectedKey,
  onOpen,
}: {
  detail: WorkflowRunDetail;
  selectedKey: string | null;
  onOpen: (stepKey: string) => void;
}) {
  const headingId = useId();
  const partial = detail.status === 'completed_with_errors';
  const tone = useStatusTone(partial ? detail.status : 'failed');
  if (!detail.error_count) return null;
  const notes = [
    detail.errors_omitted > 0 &&
      `${plural(detail.errors_omitted, 'error')} left out because the list is too long.`,
    detail.errors_withheld > 0 &&
      `${plural(detail.errors_withheld, 'error')} in activity results. Only people who can edit this can read results.`,
  ].filter((note): note is string => Boolean(note));

  return (
    <Box
      component="section"
      aria-labelledby={headingId}
      style={{ '--run-errors-tone': tone } as React.CSSProperties}
      sx={{
        bgcolor: alpha(tone, 0.06),
        border: 1,
        borderColor: alpha(tone, 0.5),
        borderRadius: 1,
        mb: 3,
        overflow: 'hidden',
      }}
    >
      <Typography
        id={headingId}
        component="h3"
        variant="h4"
        sx={{ px: 1.5, py: 1.5 }}
      >
        {plural(detail.error_count, 'error')} in this run
      </Typography>
      {detail.errors.length > 0 && (
        <Box component="ul" sx={{ listStyle: 'none', m: 0, p: 0 }}>
          {detail.errors.map((error, index) => {
            const stepKey = errorStepKey(error);
            return (
              <ErrorGroup
                // eslint-disable-next-line @eslint-react/no-array-index-key -- two causes of one activity have no other identity
                key={`${error.activity_id}:${index}`}
                error={error}
                selected={stepKey !== null && stepKey === selectedKey}
                onOpen={onOpen}
              />
            );
          })}
        </Box>
      )}
      {notes.map((note) => (
        <Typography
          key={note}
          variant="body2"
          color="text.secondary"
          sx={{ borderTop: 1, borderColor: 'divider', px: 1.5, py: 1.25 }}
        >
          {note}
        </Typography>
      ))}
    </Box>
  );
}
