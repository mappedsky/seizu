import { FormEvent } from 'react';
import {
  Box,
  Chip,
  CircularProgress,
  InputAdornment,
  Link,
  Stack,
  TextField,
  Typography,
} from '@mui/material';
import SearchIcon from '@mui/icons-material/Search';
import { Link as RouterLink, useLocation, useNavigate } from 'react-router-dom';

import ListPageHeader from 'src/components/ListPageHeader';
import PageTitle from 'src/components/PageTitle';
import { usePermissionState } from 'src/hooks/usePermissions';
import {
  SEARCH_QUERY_MAX_CHARS,
  type ReportSearchResult,
  useReportSearch,
  searchLocationState,
  searchQueryFromState,
} from 'src/hooks/useReportSearch';
import { pageContentSx } from 'src/theme/layout';
import { fontFamilyMono } from 'src/theme/typography';

const KIND_LABELS: Record<string, string> = {
  name: 'Name',
  heading: 'Row',
  caption: 'Panel',
  markdown: 'Text',
  cypher: 'Query',
};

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

function SearchResult({ result }: { result: ReportSearchResult }) {
  const { report, matches } = result;
  return (
    <Box component="li" sx={{ listStyle: 'none' }}>
      <Link
        component={RouterLink}
        to={`/app/reports/${encodeURIComponent(report.report_id)}`}
        variant="h6"
        underline="hover"
      >
        {report.name}
      </Link>
      <Stack spacing={1} sx={{ mt: 1 }}>
        {matches
          .filter((match) => match.kind !== 'name')
          .map((match) => (
            <Box
              key={`${match.kind}\u0000${match.heading ?? ''}\u0000${match.snippet}`}
            >
              <Stack direction="row" spacing={1} sx={{ alignItems: 'center' }}>
                <Chip
                  size="small"
                  variant="outlined"
                  label={KIND_LABELS[match.kind] ?? match.kind}
                />
                {match.heading ? (
                  <Typography variant="body2" color="text.secondary">
                    {match.heading}
                  </Typography>
                ) : null}
              </Stack>
              <Typography
                variant="body2"
                sx={{
                  mt: 0.5,
                  whiteSpace: 'pre-wrap',
                  overflowWrap: 'anywhere',
                  ...(match.kind === 'cypher'
                    ? { fontFamily: fontFamilyMono }
                    : {}),
                }}
              >
                {match.snippet}
              </Typography>
            </Box>
          ))}
      </Stack>
    </Box>
  );
}

const Search = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const query = searchQueryFromState(location.state);
  const { hasPermission, loading: permissionsLoading } = usePermissionState();
  const canRead = hasPermission('reports:read');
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
    body = (
      <Typography color="text.secondary">
        Search the names, headings, text and queries of the reports you can see.
        Words match as prefixes; use quotes for a phrase and a leading minus to
        exclude a word.
      </Typography>
    );
  } else if (error) {
    body = (
      <Typography color="error">
        {error instanceof Error ? error.message : 'Search failed'}
      </Typography>
    );
  } else if (loading || !response) {
    body = (
      <Box sx={{ display: 'flex', justifyContent: 'center', p: 4 }}>
        <CircularProgress aria-label="Searching" />
      </Box>
    );
  } else if (response.results.length === 0) {
    body = <Typography>No reports match “{response.query}”.</Typography>;
  } else {
    body = (
      <Stack component="ul" spacing={3} sx={{ p: 0, m: 0 }}>
        {response.results.map((result) => (
          <SearchResult key={result.report.report_id} result={result} />
        ))}
      </Stack>
    );
  }

  return (
    <Box sx={pageContentSx}>
      <PageTitle>
        {query ? `${query} | Search | Seizu` : 'Search | Seizu'}
      </PageTitle>
      <ListPageHeader title="Search" />
      <Stack spacing={3} sx={{ maxWidth: 900 }}>
        <SearchForm key={query} query={query} onSubmit={submit} />
        {body}
      </Stack>
    </Box>
  );
};

export default Search;
