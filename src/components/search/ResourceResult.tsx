import { ReactNode } from 'react';
import { Box, Link, Paper, Stack, Typography } from '@mui/material';
import { Link as RouterLink } from 'react-router-dom';

import UserDisplay from 'src/components/UserDisplay';
import Marked, { segmentsOr } from 'src/components/search/Marked';
import { MetaSeparator } from 'src/components/search/ReportResult';
import { KINDS, searchTarget } from 'src/components/search/searchKinds';
import type { ResourceSearchResult } from 'src/hooks/useSearch';

/** A meta item with the separator before it, so a wrapped line never ends in one. */
function MetaItem({ children }: { children: ReactNode }) {
  return (
    <Box
      component="span"
      sx={{ display: 'inline-flex', alignItems: 'center', columnGap: 1 }}
    >
      {children}
    </Box>
  );
}

function ResourceRow({ result }: { result: ResourceSearchResult }) {
  const { label, icon: Icon } = KINDS[result.kind];
  const target = searchTarget(result.kind, result.id, result.parent_id);
  return (
    <Box
      component="li"
      sx={{
        listStyle: 'none',
        display: 'grid',
        gridTemplateColumns: '36px minmax(0, 1fr)',
        columnGap: 1.75,
        px: { xs: 2, sm: 2.5 },
        py: 1.75,
        borderBottom: 1,
        borderColor: 'divider',
        '&:last-of-type': { borderBottom: 0 },
        transition: 'background-color 150ms ease-out',
        '&:hover, &:focus-within': { bgcolor: 'action.hover' },
      }}
    >
      <Box
        aria-hidden
        sx={{
          width: 36,
          height: 36,
          borderRadius: 1,
          display: 'grid',
          placeItems: 'center',
          bgcolor: 'action.selected',
          color: 'text.secondary',
        }}
      >
        <Icon sx={{ fontSize: 20 }} />
      </Box>
      <Box sx={{ minWidth: 0 }}>
        <Stack
          direction="row"
          sx={{
            columnGap: 1,
            rowGap: 0.25,
            flexWrap: 'wrap',
            alignItems: 'baseline',
          }}
        >
          <Link
            component={RouterLink}
            to={target.to}
            state={target.state}
            underline="hover"
            color="text.primary"
            sx={{
              fontSize: 16,
              fontWeight: 600,
              lineHeight: 1.4,
              '&:hover': { color: 'primary.main' },
              '&:focus-visible': {
                outline: 2,
                outlineColor: 'primary.main',
                outlineOffset: 2,
                borderRadius: '2px',
              },
            }}
          >
            <Marked
              segments={segmentsOr(result.name_segments, result.name)}
              inTitle
            />
          </Link>
          {result.parent_name ? (
            <Typography
              component="span"
              variant="body2"
              sx={{ color: 'text.secondary' }}
            >
              in {result.parent_name}
            </Typography>
          ) : null}
        </Stack>
        {result.snippet ? (
          <Typography
            variant="body2"
            sx={{
              mt: 0.25,
              color: 'text.secondary',
              lineHeight: 1.6,
              maxWidth: '75ch',
              overflowWrap: 'anywhere',
              display: '-webkit-box',
              WebkitLineClamp: 2,
              WebkitBoxOrient: 'vertical',
              overflow: 'hidden',
            }}
          >
            <Marked segments={segmentsOr(result.segments, result.snippet)} />
          </Typography>
        ) : null}
        <Stack
          direction="row"
          sx={{
            mt: 0.5,
            columnGap: 1,
            flexWrap: 'wrap',
            alignItems: 'center',
            color: 'text.secondary',
            typography: 'caption',
          }}
        >
          <span>{label}</span>
          {result.enabled === false ? (
            <MetaItem>
              <MetaSeparator />
              Disabled
            </MetaItem>
          ) : null}
          {result.updated_at ? (
            <MetaItem>
              <MetaSeparator />
              Updated {new Date(result.updated_at).toLocaleString()}
              {result.updated_by ? (
                <>
                  {' '}
                  by <UserDisplay userId={result.updated_by} />
                </>
              ) : null}
            </MetaItem>
          ) : null}
        </Stack>
      </Box>
    </Box>
  );
}

/** Records other than reports, as rows of one outlined list. */
export default function ResourceList({
  results,
}: {
  results: ResourceSearchResult[];
}) {
  return (
    <Paper variant="outlined" sx={{ overflow: 'hidden' }}>
      <Box component="ol" sx={{ p: 0, m: 0 }}>
        {results.map((result) => (
          <ResourceRow
            key={`${result.kind}\u0000${result.parent_id ?? ''}\u0000${result.id}`}
            result={result}
          />
        ))}
      </Box>
    </Paper>
  );
}
