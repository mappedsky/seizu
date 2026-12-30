import { useId, useRef, useState } from 'react';
import { Box, ClickAwayListener, IconButton, Typography } from '@mui/material';
import Close from '@mui/icons-material/Close';
import FilterList from '@mui/icons-material/FilterList';

export interface LegendGroup {
  group: string;
  count: number;
  color: string;
}

/** What the legend has lit: a node group or a relationship type. */
export type LegendFocus = { kind: 'group' | 'type'; value: string };

/** How many entries a legend row lists before folding the rest into a count. */
const LEGEND_MAX_ENTRIES = 8;

/** A panel this narrow gets one line, with the key behind a button. */
export const NARROW_PANEL = '@container (max-width: 560px)';

const legendChipSx = {
  alignItems: 'center',
  bgcolor: 'transparent',
  border: 1,
  borderColor: 'transparent',
  borderRadius: 999,
  color: 'text.primary',
  display: 'inline-flex',
  font: 'inherit',
  fontSize: '0.75rem',
  gap: 0.75,
  lineHeight: 1,
  px: 0.875,
  py: 0.5,
  whiteSpace: 'nowrap',
  // Room for a finger.
  [NARROW_PANEL]: { flexShrink: 0, minHeight: 36 },
} as const;

function LegendChip({
  swatch,
  name,
  count,
  active,
  onToggle,
}: {
  swatch: React.ReactNode;
  name: string;
  count: number;
  active: boolean;
  /** Absent when the row has one entry: lighting it would light everything. */
  onToggle?: () => void;
}) {
  const content = (
    <>
      {swatch}
      <span>{name}</span>
      <Box
        component="span"
        sx={{ color: 'text.secondary', fontVariantNumeric: 'tabular-nums' }}
      >
        {count}
      </Box>
    </>
  );
  if (!onToggle) {
    return (
      <Box component="span" sx={legendChipSx}>
        {content}
      </Box>
    );
  }
  return (
    <Box
      component="button"
      type="button"
      aria-pressed={active}
      onClick={onToggle}
      sx={{
        ...legendChipSx,
        cursor: 'pointer',
        ...(active && {
          bgcolor: 'action.selected',
          borderColor: 'primary.main',
        }),
        '&:hover': { bgcolor: active ? 'action.selected' : 'action.hover' },
        '&:focus-visible': { outline: 2, outlineColor: 'primary.main' },
      }}
    >
      {content}
    </Box>
  );
}

function LegendRow({
  title,
  label,
  children,
  folded,
}: {
  title: string;
  label: string;
  children: React.ReactNode;
  folded: number;
}) {
  return (
    <>
      <Typography
        component="p"
        variant="caption"
        sx={{ color: 'text.secondary', py: 0.5, whiteSpace: 'nowrap' }}
      >
        {title}
      </Typography>
      <Box
        role="group"
        aria-label={label}
        sx={{
          display: 'flex',
          flexWrap: 'wrap',
          gap: 0.5,
          minWidth: 0,
        }}
      >
        {children}
        {folded > 0 ? (
          <Typography
            variant="caption"
            sx={{
              alignSelf: 'center',
              color: 'text.secondary',
              px: 0.5,
              whiteSpace: 'nowrap',
            }}
          >
            +{folded} more
          </Typography>
        ) : null}
      </Box>
    </>
  );
}

/**
 * The key to the chart, in a strip above it so it never covers a star: one
 * row for the node groups (colour) and one for the relationship types (stroke),
 * each entry with its count. An entry is a button that lights it. A narrow panel
 * shows the totals, or the entry that is lit, and opens the rows from a button;
 * the search takes that line over while it is open.
 */
export function GraphLegend({
  groups,
  types,
  nodeCount,
  linkCount,
  edgeColor,
  active,
  onToggle,
  search,
  searching,
}: {
  groups: LegendGroup[];
  types: Array<{ type: string; count: number; dash: string | undefined }>;
  nodeCount: number;
  linkCount: number;
  edgeColor: string;
  active: LegendFocus | null;
  onToggle: (focus: LegendFocus) => void;
  /** Shown at the strip's end. */
  search?: React.ReactNode;
  /** Whether the search has the strip to itself in a narrow panel. */
  searching: boolean;
}) {
  const shownGroups = groups.slice(0, LEGEND_MAX_ENTRIES);
  const shownTypes = types.slice(0, LEGEND_MAX_ENTRIES);
  const isActive = (kind: LegendFocus['kind'], value: string) =>
    active?.kind === kind && active.value === value;
  const [open, setOpen] = useState(false);
  const keyId = useId();
  const buttonRef = useRef<HTMLButtonElement>(null);
  const plural = (n: number, noun: string) =>
    `${n} ${noun}${n === 1 ? '' : 's'}`;
  // The chart it lights is under the open key.
  const choose = (focus: LegendFocus) => {
    setOpen(false);
    onToggle(focus);
  };
  return (
    <ClickAwayListener onClickAway={() => setOpen(false)}>
      <Box
        onKeyDown={(event) => {
          if (event.key !== 'Escape' || !open) return;
          event.stopPropagation();
          setOpen(false);
          buttonRef.current?.focus();
        }}
        sx={{
          alignItems: 'start',
          borderBottom: 1,
          borderColor: 'divider',
          columnGap: 2,
          display: 'flex',
          flexShrink: 0,
          px: 2,
          py: 0.5,
          [NARROW_PANEL]: {
            alignItems: 'center',
            columnGap: 0.5,
            minHeight: 48,
            position: 'relative',
            pr: 0.5,
            py: 0,
          },
        }}
      >
        <Box
          sx={{
            display: 'none',
            [NARROW_PANEL]: {
              alignItems: 'center',
              display: searching ? 'none' : 'flex',
              flex: 1,
              minWidth: 0,
            },
          }}
        >
          <Box sx={{ display: 'flex', flex: 1, minWidth: 0 }}>
            {active ? (
              <Box
                component="button"
                type="button"
                aria-label={`Clear filter ${active.value}`}
                onClick={() => choose(active)}
                sx={{
                  ...legendChipSx,
                  bgcolor: 'action.selected',
                  borderColor: 'primary.main',
                  cursor: 'pointer',
                  maxWidth: '100%',
                  ml: -0.5,
                  [NARROW_PANEL]: { minHeight: 36, minWidth: 0 },
                }}
              >
                <Typography
                  component="span"
                  noWrap
                  sx={{ fontSize: 'inherit' }}
                >
                  {active.value}
                </Typography>
                <Close sx={{ fontSize: 16 }} />
              </Box>
            ) : (
              <Typography
                variant="caption"
                noWrap
                sx={{ color: 'text.secondary' }}
              >
                {plural(nodeCount, 'node')} ·{' '}
                {plural(linkCount, 'relationship')}
              </Typography>
            )}
          </Box>
          <IconButton
            ref={buttonRef}
            aria-label="Filter by type"
            aria-controls={keyId}
            aria-expanded={open}
            color={active || open ? 'primary' : 'default'}
            onClick={() => setOpen(!open)}
            sx={{ flexShrink: 0, height: 44, width: 44 }}
          >
            <FilterList fontSize="small" />
          </IconButton>
        </Box>
        <Box
          id={keyId}
          sx={{
            alignItems: 'start',
            columnGap: 1.5,
            display: 'grid',
            flex: 1,
            gridTemplateColumns: 'auto minmax(0, 1fr)',
            minWidth: 0,
            rowGap: 0.25,
            [NARROW_PANEL]: {
              bgcolor: 'background.paper',
              borderBottom: 1,
              borderColor: 'divider',
              boxShadow: 4,
              display: open && !searching ? 'grid' : 'none',
              // Over the chart, which keeps its size and place.
              gridTemplateColumns: 'minmax(0, 1fr)',
              left: 0,
              maxHeight: 320,
              overflowY: 'auto',
              position: 'absolute',
              pb: 1.5,
              pt: 0.5,
              px: 2,
              right: 0,
              top: '100%',
              zIndex: 6,
            },
          }}
        >
          <LegendRow
            title={plural(nodeCount, 'node')}
            label="Node groups"
            folded={groups.length - shownGroups.length}
          >
            {shownGroups.map(({ group, count, color }) => (
              <LegendChip
                key={group}
                name={group}
                count={count}
                active={isActive('group', group)}
                onToggle={
                  groups.length > 1
                    ? () => choose({ kind: 'group', value: group })
                    : undefined
                }
                swatch={
                  <Box
                    component="span"
                    aria-hidden
                    sx={{
                      bgcolor: color,
                      borderRadius: '50%',
                      flexShrink: 0,
                      height: 8,
                      width: 8,
                    }}
                  />
                }
              />
            ))}
          </LegendRow>
          {linkCount > 0 ? (
            <LegendRow
              title={plural(linkCount, 'relationship')}
              label="Relationship types"
              folded={types.length - shownTypes.length}
            >
              {shownTypes.map(({ type, count, dash }) => (
                <LegendChip
                  key={type}
                  name={type}
                  count={count}
                  active={isActive('type', type)}
                  onToggle={
                    types.length > 1
                      ? () => choose({ kind: 'type', value: type })
                      : undefined
                  }
                  swatch={
                    <Box
                      component="svg"
                      aria-hidden
                      viewBox="0 0 18 8"
                      sx={{ flexShrink: 0, height: 8, width: 18 }}
                    >
                      <line
                        x1="0"
                        y1="4"
                        x2="13"
                        y2="4"
                        stroke={edgeColor}
                        strokeWidth="1.5"
                        strokeDasharray={dash}
                      />
                      <path d="M12 1 L18 4 L12 7 Z" fill={edgeColor} />
                    </Box>
                  }
                />
              ))}
            </LegendRow>
          ) : null}
        </Box>
        {search}
      </Box>
    </ClickAwayListener>
  );
}
