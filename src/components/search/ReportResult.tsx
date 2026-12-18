import { ReactNode, useState } from 'react';
import { Box, Button, Link, Paper, Stack, Typography } from '@mui/material';
import { useTheme } from '@mui/material/styles';
import LockOutlinedIcon from '@mui/icons-material/LockOutlined';
import { Link as RouterLink } from 'react-router-dom';

import type { components } from 'src/api/openapi.generated';
import UserDisplay from 'src/components/UserDisplay';
import Marked from 'src/components/search/Marked';
import type { ReportSearchResult } from 'src/hooks/useSearch';
import { hueFor, type Hue } from 'src/theme/brand';
import { fontFamilyMono, fontSizeMin } from 'src/theme/typography';

type Match = components['schemas']['ReportSearchMatch'];
type Segment = components['schemas']['SearchSegment'];

/** Each kind of match, keyed by a brand hue the way graph legends key series. */
const MATCH_KINDS: Record<string, { label: string; hue: Hue }> = {
  heading: { label: 'Row', hue: 'aurora' },
  caption: { label: 'Panel', hue: 'pulsar' },
  markdown: { label: 'Text', hue: 'starlight' },
  cypher: { label: 'Query', hue: 'beacon' },
};
const FALLBACK_MATCH_KIND: { label: string; hue: Hue } = {
  label: 'Match',
  hue: 'starlight',
};

/** Lines of a query kept on each side of a matching line while collapsed. */
const CODE_CONTEXT_LINES = 1;

function segmentsOf(match: Match): Segment[] {
  return match.segments?.length
    ? match.segments
    : [{ text: match.snippet, matched: false }];
}

/** Markdown snippets are shown as text, without their emphasis markers. */
function withoutMarkdownEmphasis(segments: Segment[]): Segment[] {
  return segments.map((s) => ({
    ...s,
    text: s.text.replace(/\*\*|__/g, ''),
  }));
}

function splitLines(segments: Segment[]): Segment[][] {
  const lines: Segment[][] = [[]];
  for (const segment of segments) {
    segment.text.split('\n').forEach((piece, index) => {
      if (index > 0) lines.push([]);
      if (piece) lines[lines.length - 1].push({ ...segment, text: piece });
    });
  }
  return lines;
}

/** Which lines to show collapsed: the matching ones and their neighbours. */
function visibleLines(lines: Segment[][]): Set<number> {
  const shown = new Set<number>();
  lines.forEach((line, index) => {
    if (!line.some((s) => s.matched)) return;
    for (
      let near = index - CODE_CONTEXT_LINES;
      near <= index + CODE_CONTEXT_LINES;
      near += 1
    ) {
      if (near >= 0 && near < lines.length) shown.add(near);
    }
  });
  return shown.size ? shown : new Set(lines.map((_, index) => index));
}

/** A query, numbered, clipped to the lines around its matches until expanded. */
function CodeSnippet({ segments }: { segments: Segment[] }) {
  const [expanded, setExpanded] = useState(false);
  const lines = splitLines(segments);
  const collapsed = visibleLines(lines);
  const hidden = lines.length - collapsed.size;
  const gutter = `${String(lines.length).length + 2}ch`;

  const rows: ReactNode[] = [];
  lines.forEach((line, index) => {
    if (!expanded && !collapsed.has(index)) {
      if (index === 0 || collapsed.has(index - 1)) {
        rows.push(
          <Box
            // Lines are positional, and a query's lines never reorder.
            // eslint-disable-next-line @eslint-react/no-array-index-key
            key={`gap-${index}`}
            aria-hidden
            sx={{ color: 'text.disabled', pl: gutter }}
          >
            ⋯
          </Box>,
        );
      }
      return;
    }
    rows.push(
      // eslint-disable-next-line @eslint-react/no-array-index-key
      <Box key={index} sx={{ display: 'flex' }}>
        <Box
          component="span"
          aria-hidden
          sx={{
            flex: `0 0 ${gutter}`,
            color: 'text.disabled',
            userSelect: 'none',
            textAlign: 'right',
            pr: '2ch',
            fontVariantNumeric: 'tabular-nums',
          }}
        >
          {index + 1}
        </Box>
        <Box
          component="span"
          sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', minWidth: 0 }}
        >
          <Marked segments={line} />
        </Box>
      </Box>,
    );
  });

  return (
    <Box>
      <Box
        component="pre"
        sx={{
          m: 0,
          py: 1,
          pr: 1.5,
          borderRadius: 1,
          bgcolor: 'action.hover',
          fontFamily: fontFamilyMono,
          fontSize: 12.5,
          lineHeight: 1.65,
        }}
      >
        {rows}
      </Box>
      {hidden > 0 ? (
        <Button
          size="small"
          onClick={() => setExpanded((value) => !value)}
          aria-expanded={expanded}
          sx={{ mt: 0.5, ml: -0.75, textTransform: 'none', fontWeight: 500 }}
        >
          {expanded
            ? 'Show matching lines only'
            : `Show all ${lines.length} lines`}
        </Button>
      ) : null}
    </Box>
  );
}

function KindKey({ kind }: { kind: string }) {
  const theme = useTheme();
  const { label, hue } = MATCH_KINDS[kind] ?? FALLBACK_MATCH_KIND;
  const color = hueFor(hue, theme.palette.mode);
  return (
    <Stack
      direction="row"
      spacing={0.75}
      sx={{ alignItems: 'center', height: 22, flexShrink: 0 }}
    >
      <Box
        aria-hidden
        sx={{ width: 7, height: 7, borderRadius: '50%', bgcolor: color }}
      />
      <Typography
        component="span"
        sx={{
          color,
          fontSize: fontSizeMin,
          fontWeight: 600,
          letterSpacing: '0.06em',
          textTransform: 'uppercase',
        }}
      >
        {label}
      </Typography>
    </Stack>
  );
}

function MatchRow({ match }: { match: Match }) {
  const segments = segmentsOf(match);
  const isHeading = match.kind === 'heading';
  return (
    <Box
      component="li"
      sx={{
        listStyle: 'none',
        display: 'grid',
        gridTemplateColumns: { xs: '1fr', sm: '72px minmax(0, 1fr)' },
        columnGap: 2,
        rowGap: 0.5,
      }}
    >
      <KindKey kind={match.kind} />
      <Box sx={{ minWidth: 0 }}>
        {match.heading && !isHeading ? (
          <Typography
            variant="body2"
            sx={{ fontWeight: 600, lineHeight: '22px', mb: 0.5 }}
          >
            {match.heading}
          </Typography>
        ) : null}
        {match.kind === 'cypher' ? (
          <CodeSnippet segments={segments} />
        ) : (
          <Typography
            variant="body2"
            sx={{
              color: isHeading ? 'text.primary' : 'text.secondary',
              fontWeight: isHeading ? 600 : undefined,
              lineHeight: isHeading ? '22px' : 1.6,
              whiteSpace: 'pre-wrap',
              overflowWrap: 'anywhere',
              maxWidth: '75ch',
            }}
          >
            <Marked
              segments={
                match.kind === 'markdown'
                  ? withoutMarkdownEmphasis(segments)
                  : segments
              }
            />
          </Typography>
        )}
      </Box>
    </Box>
  );
}

export function MetaSeparator() {
  return (
    <Box component="span" aria-hidden sx={{ color: 'text.disabled' }}>
      ·
    </Box>
  );
}

export function ResultCard({
  result,
  spaceNames,
}: {
  result: ReportSearchResult;
  spaceNames: Map<string, string>;
}) {
  const { report, matches } = result;
  const nameMatch = matches.find((m) => m.kind === 'name');
  const evidence = matches.filter((m) => m.kind !== 'name');
  const space = report.space_id ? spaceNames.get(report.space_id) : undefined;
  return (
    <Paper
      component="li"
      variant="outlined"
      sx={{
        listStyle: 'none',
        p: { xs: 2, sm: 2.5 },
        transition: 'border-color 150ms ease-out',
        '&:hover, &:focus-within': { borderColor: 'primary.main' },
      }}
    >
      <Link
        component={RouterLink}
        to={`/app/reports/${encodeURIComponent(report.report_id)}`}
        underline="hover"
        color="text.primary"
        sx={{
          display: 'inline-block',
          fontSize: 20,
          fontWeight: 600,
          letterSpacing: '-0.01em',
          lineHeight: 1.35,
          textWrap: 'balance',
          '&:hover': { color: 'primary.main' },
          '&:focus-visible': {
            outline: 2,
            outlineColor: 'primary.main',
            outlineOffset: 2,
            borderRadius: '2px',
          },
        }}
      >
        {nameMatch ? (
          <Marked segments={segmentsOf(nameMatch)} inTitle />
        ) : (
          report.name
        )}
      </Link>
      <Stack
        direction="row"
        sx={{
          mt: 0.5,
          columnGap: 1,
          rowGap: 0.25,
          flexWrap: 'wrap',
          alignItems: 'center',
          color: 'text.secondary',
          typography: 'body2',
        }}
      >
        {space ? (
          <>
            <span>{space}</span>
            <MetaSeparator />
          </>
        ) : null}
        {report.access.scope === 'private' ? (
          <Stack
            component="span"
            direction="row"
            spacing={0.5}
            sx={{ alignItems: 'center' }}
          >
            <LockOutlinedIcon sx={{ fontSize: 15 }} />
            <span>Private draft</span>
          </Stack>
        ) : (
          <span>Public</span>
        )}
        <MetaSeparator />
        <Box component="span" sx={{ fontVariantNumeric: 'tabular-nums' }}>
          v{report.current_version}
        </Box>
        <MetaSeparator />
        <span>
          Updated {new Date(report.updated_at).toLocaleString()} by{' '}
          <UserDisplay userId={report.updated_by || report.created_by} />
        </span>
      </Stack>
      {evidence.length ? (
        <Stack
          component="ul"
          spacing={2}
          sx={{
            p: 0,
            m: 0,
            mt: 2,
            pt: 2,
            borderTop: 1,
            borderColor: 'divider',
          }}
        >
          {evidence.map((match) => (
            <MatchRow
              key={`${match.kind}\u0000${match.heading ?? ''}\u0000${match.snippet}`}
              match={match}
            />
          ))}
        </Stack>
      ) : null}
    </Paper>
  );
}
