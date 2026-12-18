import { FormEvent, ReactNode } from 'react';
import {
  Alert,
  Box,
  Button,
  Chip,
  InputAdornment,
  Paper,
  Skeleton,
  Stack,
  Tab,
  Tabs,
  TextField,
  Typography,
} from '@mui/material';
import SearchIcon from '@mui/icons-material/Search';
import { useLocation, useNavigate } from 'react-router-dom';

import ListPageHeader from 'src/components/ListPageHeader';
import PageTitle from 'src/components/PageTitle';
import { ResultCard } from 'src/components/search/ReportResult';
import ResourceList from 'src/components/search/ResourceResult';
import { SECTIONS } from 'src/components/search/searchKinds';
import { useFeature } from 'src/features.context';
import { usePermissionState } from 'src/hooks/usePermissions';
import {
  SEARCH_QUERY_MAX_CHARS,
  type ReportSearchResult,
  type ResourceSearchResult,
  type SearchResponse,
  type SearchSection,
  useSearch,
  searchLocationState,
  searchQueryFromState,
  searchSectionFromState,
} from 'src/hooks/useSearch';
import { useSpacesList } from 'src/hooks/useSpacesApi';
import { pageContentSx } from 'src/theme/layout';
import { fontFamilyMono } from 'src/theme/typography';

type TabValue = SearchSection | 'all';

/** How many of each section the All tab shows before "See all". */
const ALL_REPORTS = 3;
const ALL_RESOURCES = 5;

/** Searches the empty page offers, each showing one piece of the syntax. */
const EXAMPLES: { query: string; teaches: string }[] = [
  { query: 'cve', teaches: 'prefixes: also finds CVEs and cve_id' },
  { query: '"internet exposed"', teaches: 'an exact phrase' },
  { query: 'bucket OR volume', teaches: 'either word' },
  { query: 'iam -role', teaches: 'leave a word out' },
];

/** The sections a user may search, mirroring what the API decides from the same permissions. */
function useReadableSections(): SearchSection[] | null {
  const { hasPermission, loading } = usePermissionState();
  const chatSchedules = useFeature('chat_schedules');
  if (loading) return null;
  const sections: SearchSection[] = [];
  if (hasPermission('reports:read')) sections.push('reports');
  if (hasPermission('spaces:read')) sections.push('spaces');
  if (hasPermission('workflows:read')) sections.push('workflows');
  if (hasPermission('toolsets:read') || hasPermission('tools:read'))
    sections.push('toolsets');
  if (hasPermission('plugins:read')) sections.push('plugins');
  if (chatSchedules && hasPermission('chat:schedule'))
    sections.push('scheduled_chats');
  return sections;
}

interface Found {
  reports: ReportSearchResult[];
  resources: Partial<Record<SearchSection, ResourceSearchResult[]>>;
  truncated: Set<SearchSection>;
}

function grouped(response: SearchResponse): Found {
  const resources: Found['resources'] = {};
  for (const result of response.resources) {
    (resources[result.section] ??= []).push(result);
  }
  return {
    reports: response.reports,
    resources,
    truncated: new Set(response.truncated ?? []),
  };
}

function countOf(found: Found, section: SearchSection): number {
  return section === 'reports'
    ? found.reports.length
    : (found.resources[section]?.length ?? 0);
}

function countLabel(found: Found, section: SearchSection): string {
  const count = countOf(found, section);
  return found.truncated.has(section) ? `${count}+` : String(count);
}

function Count({ children }: { children: ReactNode }) {
  return (
    <Box
      component="span"
      sx={{
        ml: 0.5,
        px: 0.75,
        minWidth: 20,
        borderRadius: 999,
        bgcolor: 'action.selected',
        color: 'text.secondary',
        fontSize: 12,
        fontWeight: 600,
        lineHeight: '20px',
        textAlign: 'center',
        fontVariantNumeric: 'tabular-nums',
      }}
    >
      {children}
    </Box>
  );
}

function ReportCards({
  results,
  spaceNames,
}: {
  results: ReportSearchResult[];
  spaceNames: Map<string, string>;
}) {
  return (
    <Stack component="ol" spacing={1.5} sx={{ p: 0, m: 0 }}>
      {results.map((result) => (
        <ResultCard
          key={result.report.report_id}
          result={result}
          spaceNames={spaceNames}
        />
      ))}
    </Stack>
  );
}

function SectionResults({
  section,
  found,
  spaceNames,
  limit,
}: {
  section: SearchSection;
  found: Found;
  spaceNames: Map<string, string>;
  limit?: number;
}) {
  if (section === 'reports') {
    return (
      <ReportCards
        results={found.reports.slice(0, limit)}
        spaceNames={spaceNames}
      />
    );
  }
  return (
    <ResourceList results={(found.resources[section] ?? []).slice(0, limit)} />
  );
}

/** Every section with matches, its best few each, most relevant section kind first. */
function AllResults({
  sections,
  found,
  spaceNames,
  onSee,
}: {
  sections: SearchSection[];
  found: Found;
  spaceNames: Map<string, string>;
  onSee: (section: SearchSection) => void;
}) {
  return (
    <Stack spacing={4}>
      {sections
        .filter((section) => countOf(found, section) > 0)
        .map((section) => {
          const limit = section === 'reports' ? ALL_REPORTS : ALL_RESOURCES;
          const more = countOf(found, section) > limit;
          const { label, icon: Icon } = SECTIONS[section];
          return (
            <Box
              key={section}
              component="section"
              aria-labelledby={`search-${section}`}
            >
              <Stack
                direction="row"
                spacing={1}
                sx={{ alignItems: 'center', mb: 1.25 }}
              >
                <Icon sx={{ fontSize: 20, color: 'text.secondary' }} />
                <Typography
                  id={`search-${section}`}
                  component="h2"
                  sx={{ fontSize: 17, fontWeight: 600 }}
                >
                  {label}
                </Typography>
                <Count>{countLabel(found, section)}</Count>
                <Box sx={{ flexGrow: 1 }} />
                {more ? (
                  <Button
                    size="small"
                    onClick={() => onSee(section)}
                    sx={{ textTransform: 'none', fontWeight: 500 }}
                  >
                    See all {label.toLowerCase()}
                  </Button>
                ) : null}
              </Stack>
              <SectionResults
                section={section}
                found={found}
                spaceNames={spaceNames}
                limit={limit}
              />
            </Box>
          );
        })}
    </Stack>
  );
}

function Results({
  query,
  tab,
  sections,
  found,
  spaceNames,
  onTab,
}: {
  query: string;
  tab: TabValue;
  sections: SearchSection[];
  found: Found;
  spaceNames: Map<string, string>;
  onTab: (tab: TabValue) => void;
}) {
  const total = sections.reduce((sum, s) => sum + countOf(found, s), 0);
  const anyTruncated = sections.some((s) => found.truncated.has(s));
  let body: ReactNode;
  if (tab === 'all') {
    body =
      total === 0 ? (
        <NoMatches query={query} />
      ) : (
        <AllResults
          sections={sections}
          found={found}
          spaceNames={spaceNames}
          onSee={onTab}
        />
      );
  } else if (countOf(found, tab) === 0) {
    body = <NoMatches query={query} noun={SECTIONS[tab].noun} />;
  } else {
    body = (
      <Stack spacing={1.5}>
        <SectionResults section={tab} found={found} spaceNames={spaceNames} />
        {found.truncated.has(tab) ? (
          <Typography variant="body2" sx={{ color: 'text.secondary' }}>
            Showing the best {countOf(found, tab)}. Add words to narrow the
            search.
          </Typography>
        ) : null}
      </Stack>
    );
  }
  return (
    <Box>
      <Tabs
        value={tab}
        onChange={(_, value: TabValue) => onTab(value)}
        variant="scrollable"
        allowScrollButtonsMobile
        aria-label="Search sections"
        sx={{
          mb: 2.5,
          borderBottom: 1,
          borderColor: 'divider',
          minHeight: 44,
          '& .MuiTab-root': {
            minHeight: 44,
            textTransform: 'none',
            fontWeight: 500,
            px: 1.5,
            minWidth: 0,
          },
        }}
      >
        <Tab
          value="all"
          label={
            <span>
              All <Count>{anyTruncated ? `${total}+` : total}</Count>
            </span>
          }
        />
        {sections.map((section) => (
          <Tab
            key={section}
            value={section}
            label={
              <span>
                {SECTIONS[section].label}{' '}
                <Count>{countLabel(found, section)}</Count>
              </span>
            }
            sx={
              countOf(found, section) === 0
                ? { color: 'text.disabled' }
                : undefined
            }
          />
        ))}
      </Tabs>
      <Box
        role="tabpanel"
        aria-label={tab === 'all' ? 'All' : SECTIONS[tab].label}
      >
        {body}
      </Box>
    </Box>
  );
}

function NoMatches({ query, noun }: { query: string; noun?: string }) {
  return (
    <Box>
      <Typography sx={{ fontWeight: 600 }}>
        {noun ? `No ${noun} match “${query}”.` : `Nothing matches “${query}”.`}
      </Typography>
      <Typography variant="body2" sx={{ color: 'text.secondary', mt: 0.5 }}>
        Try fewer or shorter words: each word already matches the longer words
        it begins.
      </Typography>
    </Box>
  );
}

const NO_SPACES = new Map<string, string>();

/** The results with space names, for users who may read spaces. */
function ResultsWithSpaces(
  props: Omit<Parameters<typeof Results>[0], 'spaceNames'>,
) {
  const { spaces } = useSpacesList();
  const spaceNames = new Map(spaces.map((s) => [s.space_id, s.name]));
  return <Results {...props} spaceNames={spaceNames} />;
}

function SearchSkeleton() {
  return (
    <Stack spacing={1.5} role="status" aria-label="Searching">
      <Skeleton variant="rounded" height={44} sx={{ mb: 1 }} />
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
        Search the reports, spaces, workflows, toolsets, plugins and scheduled
        chats you can see: names and descriptions, and every report’s headings,
        text and queries. Each word also matches the longer words it begins.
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
        placeholder="Search Seizu"
        fullWidth
        autoFocus={!query}
        slotProps={{
          htmlInput: {
            'aria-label': 'Search',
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
  const requested = searchSectionFromState(location.state);
  const readable = useReadableSections();
  const { response, loading, error } = useSearch(readable?.length ? query : '');

  const submit = (value: string) => {
    navigate('/app/search', { state: searchLocationState(value) });
  };
  const showTab = (next: TabValue) => {
    navigate('/app/search', {
      replace: true,
      state: searchLocationState(query, next === 'all' ? undefined : next),
    });
  };

  let body;
  if (readable === null) {
    body = null;
  } else if (readable.length === 0) {
    body = (
      <Typography>You do not have access to anything to search.</Typography>
    );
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
  } else {
    // The tabs follow the sections the server searched, not the client's
    // reading of the same permissions.
    const sections = response.sections;
    const tab: TabValue =
      requested && sections.includes(requested) ? requested : 'all';
    const props = {
      query: response.query,
      tab,
      sections,
      found: grouped(response),
      onTab: showTab,
    };
    body = sections.includes('spaces') ? (
      <ResultsWithSpaces {...props} />
    ) : (
      <Results {...props} spaceNames={NO_SPACES} />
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
