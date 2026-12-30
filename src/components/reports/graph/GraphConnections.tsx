import { Box, Button, ButtonBase, Typography } from '@mui/material';
import ArrowBack from '@mui/icons-material/ArrowBack';
import ArrowForward from '@mui/icons-material/ArrowForward';
import UnfoldLess from '@mui/icons-material/UnfoldLess';
import UnfoldMore from '@mui/icons-material/UnfoldMore';
import { shortNodeLabel } from './graphLabels';

/** One node at the far end of a relationship from the selected one. */
export interface Connection {
  id: string;
  name: string;
  color: string;
}

export interface ConnectionGroup {
  type: string;
  outgoing: boolean;
  nodes: Connection[];
  /**
   * Whether any of its nodes are drawn in a stack, or null when there are too
   * few alike to fold.
   */
  folded: boolean | null;
}

const rowSx = {
  alignItems: 'center',
  display: 'flex',
  gap: 1,
  justifyContent: 'space-between',
  minHeight: 28,
} as const;

function FoldButton({
  folded,
  label,
  text,
  onClick,
}: {
  folded: boolean;
  label: string;
  text: string;
  onClick: () => void;
}) {
  const Icon = folded ? UnfoldMore : UnfoldLess;
  return (
    <Button
      size="small"
      aria-label={`${folded ? 'Expand' : 'Fold'} ${label}`}
      onClick={onClick}
      startIcon={<Icon />}
      sx={{
        flexShrink: 0,
        fontSize: '0.75rem',
        lineHeight: 1,
        minHeight: 28,
        minWidth: 0,
        px: 0.75,
        textTransform: 'none',
        '& .MuiButton-startIcon': { ml: 0, mr: 0.5 },
        '& .MuiButton-startIcon > svg': { fontSize: 16 },
      }}
    >
      {text}
    </Button>
  );
}

/** How many nodes a relationship lists before counting the rest. */
const LISTED = 12;

/**
 * What the selected node is joined to, by relationship. Each entry moves the
 * selection there, and each relationship folds into the chart or out of it.
 */
export default function GraphConnections({
  groups,
  onSelect,
  onToggle,
}: {
  groups: ConnectionGroup[];
  onSelect: (id: string) => void;
  /** Folds these relationships, or opens the stacks they are in. */
  onToggle: (groups: ConnectionGroup[], fold: boolean) => void;
}) {
  const foldable = groups.filter((g) => g.folded !== null);
  const allFolded = foldable.every((g) => g.folded);
  if (groups.length === 0) return null;
  return (
    <Box sx={{ mb: 2 }}>
      <Box sx={rowSx}>
        <Typography variant="subtitle2">Connections</Typography>
        {foldable.length > 1 ? (
          <FoldButton
            folded={allFolded}
            label="all relationships"
            text={allFolded ? 'Expand all' : 'Fold all'}
            onClick={() =>
              onToggle(
                foldable.filter((g) => g.folded === allFolded),
                !allFolded,
              )
            }
          />
        ) : null}
      </Box>
      {groups.map((group) => {
        const { type, outgoing, nodes, folded } = group;
        return (
          <Box key={`${type}-${outgoing}`} sx={{ mb: 1 }}>
            <Box sx={rowSx}>
              <Typography
                variant="caption"
                sx={{
                  alignItems: 'center',
                  color: 'text.secondary',
                  display: 'flex',
                  gap: 0.5,
                  overflowWrap: 'anywhere',
                }}
              >
                {outgoing ? (
                  <ArrowForward titleAccess="To" sx={{ fontSize: 14 }} />
                ) : (
                  <ArrowBack titleAccess="From" sx={{ fontSize: 14 }} />
                )}
                {type || 'Related'} · {nodes.length}
              </Typography>
              {folded === null ? null : (
                <FoldButton
                  folded={folded}
                  label={`${type || 'related'} ${outgoing ? 'to' : 'from'} ${nodes.length} nodes`}
                  text={folded ? 'Expand' : 'Fold'}
                  onClick={() => onToggle([group], !folded)}
                />
              )}
            </Box>
            {nodes.slice(0, LISTED).map((node, i) => (
              <ButtonBase
                key={`${node.id}-${i}`}
                onClick={() => onSelect(node.id)}
                sx={{
                  borderRadius: 1,
                  display: 'flex',
                  gap: 1,
                  justifyContent: 'flex-start',
                  minHeight: 28,
                  px: 0.75,
                  textAlign: 'left',
                  width: '100%',
                  '&:hover': { bgcolor: 'action.hover' },
                  '&:focus-visible': {
                    outline: 2,
                    outlineColor: 'primary.main',
                  },
                }}
              >
                <Box
                  component="span"
                  sx={{
                    bgcolor: node.color,
                    borderRadius: '50%',
                    flexShrink: 0,
                    height: 8,
                    width: 8,
                  }}
                />
                <Typography variant="body2" noWrap title={node.name}>
                  {shortNodeLabel(node.name, 30)}
                </Typography>
              </ButtonBase>
            ))}
            {nodes.length > LISTED ? (
              <Typography
                variant="caption"
                sx={{ color: 'text.secondary', px: 0.75 }}
              >
                +{nodes.length - LISTED} more
              </Typography>
            ) : null}
          </Box>
        );
      })}
    </Box>
  );
}
