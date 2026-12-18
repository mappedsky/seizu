import { FormEvent, ReactNode, useState } from 'react';
import {
  Alert,
  Box,
  Button,
  Chip,
  InputAdornment,
  Link,
  Paper,
  Skeleton,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import LockOutlinedIcon from '@mui/icons-material/LockOutlined';
import SearchIcon from '@mui/icons-material/Search';
import { Link as RouterLink, useLocation, useNavigate } from 'react-router-dom';

import type { components } from 'src/api/openapi.generated';
import ListPageHeader from 'src/components/ListPageHeader';
import PageTitle from 'src/components/PageTitle';
import UserDisplay from 'src/components/UserDisplay';
import { usePermissionState } from 'src/hooks/usePermissions';
import {
  SEARCH_QUERY_MAX_CHARS,
  type ReportSearchResult,
  useReportSearch,
  searchLocationState,
  searchQueryFromState,
} from 'src/hooks/useReportSearch';
import { useSpacesList } from 'src/hooks/useSpacesApi';
import { brand, hueFor, tones, type Hue } from 'src/theme/brand';
import { pageContentSx } from 'src/theme/layout';
import { fontFamilyMono, fontSizeMin } from 'src/theme/typography';

type Match = components['schemas']['ReportSearchMatch'];
type Segment = components['schemas']['ReportSearchSegment'];

/** Each kind of match, keyed by a brand hue the way graph legends key series. */
const KINDS: Record<string, { label: string; hue: Hue }> = {
  heading: { label: 'Row', hue: 'aurora' },
  caption: { label: 'Panel', hue: 'pulsar' },
  markdown: { label: 'Text', hue: 'starlight' },
  cypher: { label: 'Query', hue: 'beacon' },
};
const FALLBACK_KIND: { label: string; hue: Hue } = {
  label: 'Match',
  hue: 'starlight',
};

/** Lines of a query kept on each side of a matching line while collapsed. */
const CODE_CONTEXT_LINES = 1;

/** Searches the empty page offers, each showing one piece of the syntax. */
const EXAMPLES: { query: string; teaches: string }[] = [
  { query: 'cve', teaches: 'prefixes: also finds CVEs and cve_id' },
  { query: '"internet exposed"', teaches: 'an exact phrase' },
  { query: 'bucket OR volume', teaches: 'either word' },
  { query: 'iam -role', teaches: 'leave a word out' },
];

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

/**
 * Text with the words the search matched marked in the brand's ember: filled
 * in body text and code, underlined in a title so the name keeps its colour.
 */
function Marked({
  segments,
  inTitle = false,
}: {
  segments: Segment[];
  inTitle?: boolean;
}) {
  const theme = useTheme();
  const dark = theme.palette.mode === 'dark';
  const ember = dark ? brand.ember : tones.ember[700];
  const markSx = inTitle
    ? {
        color: 'inherit',
        bgcolor: 'transparent',
        textDecoration: 'underline',
        textDecorationColor: ember,
        textDecorationThickness: 2,
        textUnderlineOffset: '4px',
      }
    : {
        color: dark ? brand.ember : tones.ember[900],
        bgcolor: dark ? alpha(brand.ember, 0.16) : tones.ember[100],
        boxShadow: `0 1px 0 ${dark ? alpha(brand.ember, 0.55) : tones.ember[400]}`,
        borderRadius: '2px',
        px: '1px',
        fontWeight: 600,
      };
  return (
    <>
      {segments.map((segment, index) =>
        segment.matched ? (
          <Box
            // Segments are positional, and their order never changes in place.
            // eslint-disable-next-line @eslint-react/no-array-index-key
            key={index}
            component="mark"
            sx={markSx}
          >
            {segment.text}
          </Box>
        ) : (
          // eslint-disable-next-line @eslint-react/no-array-index-key
          <span key={index}>{segment.text}</span>
        ),
      )}
    </>
  );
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
  const { label, hue } = KINDS[kind] ?? FALLBACK_KIND;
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

function MetaSeparator() {
  return (
    <Box component="span" aria-hidden sx={{ color: 'text.disabled' }}>
      ·
    </Box>
  );
}

function ResultCard({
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

interface ResultListProps {
  query: string;
  results: ReportSearchResult[];
}

function ResultList({
  query,
  results,
  spaceNames,
}: ResultListProps & { spaceNames: Map<string, string> }) {
  return (
    <Box component="section" aria-label="Search results">
      <Typography
        role="status"
        variant="body2"
        sx={{ color: 'text.secondary', mb: 1.5 }}
      >
        <Box
          component="span"
          sx={{
            color: 'text.primary',
            fontWeight: 600,
            fontVariantNumeric: 'tabular-nums',
          }}
        >
          {results.length}
        </Box>{' '}
        {results.length === 1 ? 'report matches' : 'reports match'} “{query}”
      </Typography>
      <Stack component="ol" spacing={1.5} sx={{ p: 0, m: 0 }}>
        {results.map((result) => (
          <ResultCard
            key={result.report.report_id}
            result={result}
            spaceNames={spaceNames}
          />
        ))}
      </Stack>
    </Box>
  );
}

const NO_SPACES = new Map<string, string>();

/** The list with space names, for users who may read spaces. */
function ResultListWithSpaces(props: ResultListProps) {
  const { spaces } = useSpacesList();
  const spaceNames = new Map(spaces.map((s) => [s.space_id, s.name]));
  return <ResultList {...props} spaceNames={spaceNames} />;
}

function SearchSkeleton() {
  return (
    <Stack spacing={1.5} role="status" aria-label="Searching">
      {[72, 44, 44].map((height, index) => (
        // eslint-disable-next-line @eslint-react/no-array-index-key
        <Paper key={index} variant="outlined" sx={{ p: 2.5 }}>
          <Skeleton variant="text" width="38%" sx={{ fontSize: 20 }} />
          <Skeleton variant="text" width="52%" />
          <Skeleton variant="rounded" height={height} sx={{ mt: 2 }} />
        </Paper>
      ))}
    </Stack>
  );
}

function SearchHelp({ onSearch }: { onSearch: (query: string) => void }) {
  return (
    <Box>
      <Typography sx={{ color: 'text.secondary', maxWidth: '70ch' }}>
        Search the names, row headings, panel captions, text and queries of
        every report you can see. Each word also matches the longer words it
        begins.
      </Typography>
      <Stack component="ul" spacing={1} sx={{ p: 0, m: 0, mt: 2.5 }}>
        {EXAMPLES.map((example) => (
          <Stack
            key={example.query}
            component="li"
            direction="row"
            spacing={1.5}
            sx={{ listStyle: 'none', alignItems: 'center' }}
          >
            <Chip
              label={example.query}
              variant="outlined"
              clickable
              onClick={() => onSearch(example.query)}
              aria-label={`Search for ${example.query}`}
              sx={{ fontFamily: fontFamilyMono, fontSize: 12.5 }}
            />
            <Typography variant="body2" sx={{ color: 'text.secondary' }}>
              {example.teaches}
            </Typography>
          </Stack>
        ))}
      </Stack>
    </Box>
  );
}

/** The search box, keyed on the route's query so it resets when that changes. */
function SearchForm({
  query,
  onSubmit,
}: {
  query: string;
  onSubmit: (value: string) => void;
}) {
  const handleSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const value = new FormData(event.currentTarget).get('q');
    onSubmit(typeof value === 'string' ? value : '');
  };
  return (
    <Box component="form" role="search" onSubmit={handleSubmit}>
      <TextField
        name="q"
        defaultValue={query}
        placeholder="Search reports"
        fullWidth
        autoFocus={!query}
        slotProps={{
          htmlInput: {
            'aria-label': 'Search reports',
            maxLength: SEARCH_QUERY_MAX_CHARS,
          },
          input: {
            startAdornment: (
              <InputAdornment position="start">
                <SearchIcon />
              </InputAdornment>
            ),
          },
        }}
      />
    </Box>
  );
}

const Search = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const query = searchQueryFromState(location.state);
  const { hasPermission, loading: permissionsLoading } = usePermissionState();
  const canRead = hasPermission('reports:read');
  const canReadSpaces = hasPermission('spaces:read');
  const { response, loading, error } = useReportSearch(query, canRead);

  const submit = (value: string) => {
    navigate('/app/search', { state: searchLocationState(value) });
  };

  let body;
  if (permissionsLoading) {
    body = null;
  } else if (!canRead) {
    body = <Typography>You do not have access to reports.</Typography>;
  } else if (!query.trim()) {
    body = <SearchHelp onSearch={submit} />;
  } else if (error) {
    body = (
      <Alert severity="error">
        {error instanceof Error ? error.message : 'Search failed'}
      </Alert>
    );
  } else if (loading || !response) {
    body = <SearchSkeleton />;
  } else if (response.results.length === 0) {
    body = (
      <Box>
        <Typography sx={{ fontWeight: 600 }}>
          No reports match “{response.query}”.
        </Typography>
        <Typography variant="body2" sx={{ color: 'text.secondary', mt: 0.5 }}>
          Try fewer or shorter words: each word already matches the longer words
          it begins.
        </Typography>
      </Box>
    );
  } else if (canReadSpaces) {
    body = (
      <ResultListWithSpaces query={response.query} results={response.results} />
    );
  } else {
    body = (
      <ResultList
        query={response.query}
        results={response.results}
        spaceNames={NO_SPACES}
      />
    );
  }

  return (
    <Box sx={pageContentSx}>
      <PageTitle>
        {query ? `${query} | Search | Seizu` : 'Search | Seizu'}
      </PageTitle>
      <ListPageHeader title="Search" />
      <Stack spacing={3} sx={{ maxWidth: 960 }}>
        <SearchForm key={query} query={query} onSubmit={submit} />
        {body}
      </Stack>
    </Box>
  );
};

export default Search;
