import { useMemo } from 'react';
import { Box, Typography } from '@mui/material';
import { alpha } from '@mui/material/styles';
import type { SxProps, Theme } from '@mui/material';
import AutoAwesome from '@mui/icons-material/AutoAwesome';
import { QueryHistoryItem } from 'src/hooks/useQueryHistory';
import { fontFamilyMono } from 'src/theme/typography';
import { diffQueries, type QueryChange } from 'src/utils/queryDiff';

/** Above this length a run shows its changes rather than all of the query. */
const WHOLE_QUERY_MAX_LENGTH = 800;

export function clampLines(lines: number) {
  return {
    display: '-webkit-box',
    overflow: 'hidden',
    overflowWrap: 'anywhere',
    WebkitBoxOrient: 'vertical',
    WebkitLineClamp: lines,
  } as const;
}

/**
 * A run's list bullet: a graph node, or the sparkle Ask is known by for one
 * generated from a question. The run on screen is amber, its node ringed.
 */
export function RunBullet({
  asked,
  current,
  sx,
}: {
  asked: boolean;
  current: boolean;
  sx?: SxProps<Theme>;
}) {
  const allSx = [
    {
      color: current ? 'secondary.main' : 'primary.main',
      flexShrink: 0,
      height: 12,
      opacity: current ? 1 : 0.75,
      width: 12,
    },
    ...(Array.isArray(sx) ? sx : [sx]),
  ];
  return asked ? (
    // MUI hides an icon from screen readers unless told otherwise.
    <AutoAwesome
      role="img"
      aria-hidden={false}
      aria-label="Generated from a question"
      sx={allSx}
    />
  ) : (
    <Box component="svg" aria-hidden viewBox="0 0 12 12" sx={allSx}>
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

export function Changes({ changes }: { changes: QueryChange[] }) {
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

/** What a run changed in the query, or all of it when there is no telling. */
export function RunQuery({
  item,
  previous,
  inContext = false,
  lines,
  fontSize,
}: {
  item: QueryHistoryItem;
  /** The run before this one, when it is known. */
  previous?: QueryHistoryItem;
  /** Mark the changes within the whole query, unless it is a long one. */
  inContext?: boolean;
  /** How many lines to show at most. */
  lines: number;
  fontSize: number;
}) {
  const whole = inContext && item.query.length <= WHOLE_QUERY_MAX_LENGTH;
  const changes = useMemo(
    () => (previous ? diffQueries(previous.query, item.query) : null),
    [previous, item.query],
  );
  const shown = useMemo(
    () =>
      previous && changes?.length && whole
        ? diffQueries(previous.query, item.query, { whole })
        : changes,
    [previous, changes, whole, item.query],
  );
  if (changes?.length === 0) {
    return (
      <Typography
        variant="body2"
        sx={{
          color: 'text.secondary',
          fontSize: fontSize + 1,
          lineHeight: 1.45,
        }}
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
        ...clampLines(lines),
        color: shown || item.prompt ? 'text.secondary' : 'text.primary',
        fontFamily: fontFamilyMono,
        fontSize,
        lineHeight: 1.5,
        // Changes keep only the line breaks that end a comment.
        whiteSpace: shown ? 'pre-line' : undefined,
        '& ins': {
          bgcolor: (theme) => alpha(theme.palette.success.main, 0.18),
          borderRadius: 0.5,
          color: 'text.primary',
          fontWeight: 500,
          textDecoration: 'none',
        },
      }}
    >
      {shown ? <Changes changes={shown} /> : item.query}
    </Typography>
  );
}
