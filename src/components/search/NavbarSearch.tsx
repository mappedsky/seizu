import { useState } from 'react';
import {
  Autocomplete,
  Box,
  CircularProgress,
  IconButton,
  InputBase,
  Tooltip,
  Typography,
} from '@mui/material';
import { alpha } from '@mui/material/styles';
import SearchIcon from '@mui/icons-material/Search';
import { Link as RouterLink, useNavigate } from 'react-router-dom';

import Marked, { segmentsOr } from 'src/components/search/Marked';
import { KINDS, searchTarget } from 'src/components/search/searchKinds';
import {
  SEARCH_QUERY_MAX_CHARS,
  type SearchSuggestion,
  searchLocationState,
  useSearchSuggestions,
} from 'src/hooks/useSearch';

/** Permissions that give a user something to search; the API decides the rest. */
export const SEARCH_PERMISSIONS = [
  'reports:read',
  'spaces:read',
  'workflows:read',
  'toolsets:read',
  'tools:read',
  'plugins:read',
  'chat:schedule',
] as const;

interface SearchAll {
  kind: 'search';
  query: string;
}
type Option = SearchSuggestion | SearchAll;

function OptionRow({ option }: { option: Option }) {
  if (option.kind === 'search') {
    return (
      <>
        <SearchIcon sx={{ fontSize: 20, color: 'text.secondary' }} />
        <Typography
          variant="body2"
          noWrap
          sx={{ flex: 1, minWidth: 0, fontWeight: 500 }}
        >
          Search for “{option.query}”
        </Typography>
      </>
    );
  }
  const { label, icon: Icon } = KINDS[option.kind];
  return (
    <>
      <Icon sx={{ fontSize: 20, color: 'text.secondary' }} />
      <Box sx={{ flex: 1, minWidth: 0 }}>
        <Typography variant="body2" noWrap sx={{ fontWeight: 500 }}>
          <Marked
            segments={segmentsOr(option.name_segments, option.name)}
            inTitle
          />
        </Typography>
        {option.parent_name ? (
          <Typography
            variant="caption"
            noWrap
            component="div"
            sx={{ color: 'text.secondary' }}
          >
            in {option.parent_name}
          </Typography>
        ) : null}
      </Box>
      <Typography
        variant="caption"
        sx={{ color: 'text.secondary', flexShrink: 0 }}
      >
        {label}
      </Typography>
    </>
  );
}

/**
 * The top bar's search: suggests records by name while typing, and opens the
 * search page on Enter. Below sm it is an icon that goes straight to the page.
 */
export default function NavbarSearch() {
  const navigate = useNavigate();
  const [input, setInput] = useState('');
  const [open, setOpen] = useState(false);
  const { suggestions, loading } = useSearchSuggestions(input);
  const typed = input.trim();
  const options: Option[] = typed
    ? [{ kind: 'search', query: typed }, ...suggestions]
    : [];

  const go = (option: Option | string | null) => {
    if (option === null) return;
    if (typeof option === 'string' || option.kind === 'search') {
      const query = typeof option === 'string' ? option : option.query;
      if (!query.trim()) return;
      navigate('/app/search', { state: searchLocationState(query) });
    } else {
      const target = searchTarget(option.kind, option.id, option.parent_id);
      navigate(target.to, { state: target.state });
    }
    setInput('');
    setOpen(false);
  };

  return (
    <>
      <Autocomplete<Option, false, false, true>
        freeSolo
        value={null}
        options={options}
        // The server has already matched; the menu shows what it returned.
        filterOptions={(all) => all}
        inputValue={input}
        onInputChange={(_, value, reason) => {
          // A selection resets the input to its label; go() clears it instead.
          if (reason !== 'reset') setInput(value);
        }}
        onChange={(_, value) => go(value)}
        open={open && typed.length > 0}
        onOpen={() => setOpen(true)}
        onClose={() => setOpen(false)}
        getOptionLabel={(option) =>
          typeof option === 'string'
            ? option
            : option.kind === 'search'
              ? option.query
              : option.name
        }
        getOptionKey={(option) =>
          typeof option === 'string'
            ? option
            : option.kind === 'search'
              ? 'search'
              : `${option.kind}\u0000${option.parent_id ?? ''}\u0000${option.id}`
        }
        clearOnBlur={false}
        blurOnSelect
        handleHomeEndKeys={false}
        loading={loading && suggestions.length === 0}
        loadingText="Finding names…"
        sx={{ display: { xs: 'none', sm: 'block' }, ml: 2 }}
        slotProps={{
          popper: {
            placement: 'bottom-start',
            sx: { minWidth: { sm: 360, md: 420 } },
          },
          paper: { sx: { mt: 0.75 } },
          listbox: { sx: { maxHeight: 440 } },
        }}
        renderOption={(props, option) => {
          const { key, ...rest } = props;
          return (
            <Box
              component="li"
              key={key}
              {...rest}
              sx={{ display: 'flex', alignItems: 'center', gap: 1.5 }}
            >
              <OptionRow option={option} />
            </Box>
          );
        }}
        renderInput={(params) => (
          <Box
            ref={params.slotProps.input.ref}
            sx={(theme) => ({
              display: 'flex',
              alignItems: 'center',
              gap: 1,
              px: 1.5,
              width: { sm: 220, md: 320 },
              borderRadius: 1,
              bgcolor: alpha(theme.palette.common.white, 0.08),
              '&:focus-within': {
                bgcolor: alpha(theme.palette.common.white, 0.14),
              },
            })}
          >
            <SearchIcon fontSize="small" />
            <InputBase
              inputProps={{
                ...params.slotProps.htmlInput,
                'aria-label': 'Search',
                maxLength: SEARCH_QUERY_MAX_CHARS,
              }}
              placeholder="Search Seizu"
              sx={{ color: 'inherit', flex: 1 }}
            />
            {loading && typed ? (
              <CircularProgress
                size={14}
                color="inherit"
                aria-label="Finding names"
              />
            ) : null}
          </Box>
        )}
      />
      <Box sx={{ display: { xs: 'flex', sm: 'none' } }}>
        <Tooltip title="Search">
          <IconButton
            aria-label="Search"
            color="inherit"
            component={RouterLink}
            to="/app/search"
          >
            <SearchIcon />
          </IconButton>
        </Tooltip>
      </Box>
    </>
  );
}
