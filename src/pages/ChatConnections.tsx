import { Alert, Box, Button, Paper, Stack, Typography } from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import ArrowBackIcon from '@mui/icons-material/ArrowBack';
import { Link as RouterLink, useSearchParams } from 'react-router-dom';
import ConstellationSpinner from 'src/components/ConstellationSpinner';
import {
  ConnectionSignal,
  ExternalLinkButton,
  TIERS,
  describeConnection,
  notConnected,
  sinceLabel,
  useToneColor,
} from 'src/components/connections';
import PageTitle from 'src/components/PageTitle';
import RowMenu, { type RowMenuAction } from 'src/components/RowMenu';
import { useFeature } from 'src/features.context';
import { usePermissionState } from 'src/hooks/usePermissions';
import {
  type ChatConnection,
  useChatConnections,
} from 'src/hooks/useChatConnections';
import { pageContentSx } from 'src/theme/layout';
import { CHAT_RETURN_PARAM, chatReturnPath } from 'src/utils/chatPaths';

// Why a connection attempt came back unsuccessful, keyed by the callback's
// connect_error value.
const connectErrors: Record<string, string> = {
  denied: 'You declined the authorization, so nothing was connected.',
  connect_expired:
    'The connection attempt expired or was started in another browser. Try again.',
  state_mismatch:
    'That authorization did not match this browser’s connection attempt. Try again.',
  no_refresh_token:
    'The gateway did not grant offline access, so Seizu could not keep your connection.',
  issuer_mismatch:
    'The authorization came from a server other than this gateway’s, so it was refused.',
  unavailable: 'The gateway is unavailable. Try again later.',
};

interface RowProps {
  connection: ChatConnection;
  checking: string | null;
  onCheck: (name: string) => void;
  onConnect: (name: string) => void;
  onDisconnect: (name: string) => void;
}

function ConnectionRow({
  connection,
  checking,
  onCheck,
  onConnect,
  onDisconnect,
}: RowProps) {
  const view = describeConnection(connection);
  const statusColor = useToneColor(view.tone);
  const name = connection.proxy_name;
  const busy = checking === name;
  const locked = checking !== null;
  const unconnected = notConnected(connection);
  const needsReconnect =
    Boolean(connection.connectable) &&
    Boolean(connection.has_grant) &&
    connection.status === 'authorization_required';
  const reauthorizeUrl =
    connection.status === 'authorization_required'
      ? connection.reauthorize_url
      : null;
  const canCheck = !connection.connectable || Boolean(connection.has_grant);
  const elicitations = connection.elicitations ?? [];
  const hasDetail =
    Boolean(view.guidance) || connection.status === 'interaction_required';
  // Only a row with guidance gets the row beneath; an empty one would still
  // add its gap.
  const detailArea = hasDetail ? ' ". detail detail detail"' : '';

  // Reconnect is the recovery itself when the gateway stopped accepting the
  // grant; otherwise it stays in the menu beside Disconnect.
  const menu: RowMenuAction[] =
    connection.connectable && connection.has_grant
      ? [
          ...(needsReconnect
            ? []
            : [
                {
                  key: 'reconnect',
                  label: 'Reconnect',
                  disabled: locked,
                  onClick: () => onConnect(name),
                },
              ]),
          {
            key: 'disconnect',
            label: 'Disconnect',
            destructive: true,
            dividerBefore: !needsReconnect,
            disabled: locked,
            onClick: () => onDisconnect(name),
          },
        ]
      : [];

  return (
    <Box
      component="li"
      aria-busy={busy || undefined}
      sx={{
        display: 'grid',
        // The menu keeps its column when a row has none, so the buttons beside
        // it line up from row to row.
        gridTemplateColumns: '12px minmax(0, 1fr) auto 34px',
        gridTemplateAreas: {
          xs: `"signal main main menu" ". actions actions actions"${detailArea}`,
          sm: `"signal main actions menu"${detailArea}`,
        },
        columnGap: 2,
        rowGap: 1.5,
        alignItems: 'center',
        px: { xs: 2, sm: 3 },
        py: 2.5,
      }}
    >
      <Box sx={{ gridArea: 'signal', alignSelf: 'start', pt: '6px' }}>
        <ConnectionSignal tone={view.tone} absent={view.absent} busy={busy} />
      </Box>
      <Box sx={{ gridArea: 'main', minWidth: 0 }}>
        <Typography
          variant="h5"
          component="h3"
          sx={{ overflowWrap: 'anywhere' }}
        >
          {name}
        </Typography>
        <Typography
          variant="body2"
          component="p"
          sx={{ mt: 0.25, color: 'text.secondary' }}
        >
          <Box component="span" sx={{ color: statusColor, fontWeight: 600 }}>
            {view.label}
          </Box>
          <Box component="span" aria-hidden="true" sx={{ mx: 1 }}>
            ·
          </Box>
          {connection.observed_at ? (
            <Box
              component="time"
              dateTime={connection.observed_at}
              title={new Date(connection.observed_at).toLocaleString()}
            >
              Last observed {sinceLabel(connection.observed_at)}
            </Box>
          ) : (
            'Never observed'
          )}
        </Typography>
      </Box>
      <Stack
        direction="row"
        spacing={1.5}
        useFlexGap
        sx={{
          gridArea: 'actions',
          alignItems: 'center',
          justifySelf: { xs: 'start', sm: 'end' },
          flexWrap: 'wrap',
          '& .MuiButton-root': { whiteSpace: 'nowrap' },
          // A text button's padding would indent it from the name above.
          '& > .MuiButton-text:first-child': { ml: { xs: -1, sm: 0 } },
        }}
      >
        {unconnected && (
          <Button
            variant="contained"
            disabled={locked}
            onClick={() => onConnect(name)}
          >
            {busy ? 'Connecting…' : 'Connect'}
          </Button>
        )}
        {needsReconnect && (
          <Button
            variant="contained"
            disabled={locked}
            onClick={() => onConnect(name)}
          >
            Reconnect
          </Button>
        )}
        {reauthorizeUrl && (
          <ExternalLinkButton
            href={reauthorizeUrl}
            variant={needsReconnect ? 'text' : 'contained'}
          >
            Reauthorize
          </ExternalLinkButton>
        )}
        {canCheck && (
          <Button disabled={locked} onClick={() => onCheck(name)}>
            {busy ? 'Checking…' : 'Check connection'}
          </Button>
        )}
      </Stack>
      <Box sx={{ gridArea: 'menu', justifySelf: 'end' }}>
        {menu.length > 0 && (
          <RowMenu actions={menu} label={`More actions for ${name}`} />
        )}
      </Box>
      {hasDetail && (
        <Box sx={{ gridArea: 'detail', maxWidth: '72ch' }}>
          {view.guidance && (
            <Typography variant="body2">{view.guidance}</Typography>
          )}
          {connection.status === 'interaction_required' && (
            <Stack spacing={1.5} sx={{ mt: 1.5 }}>
              {elicitations.map((elicitation, index) => (
                <Box
                  key={elicitation.elicitation_id ?? index}
                  sx={{
                    border: 1,
                    borderColor: 'divider',
                    borderRadius: 1,
                    px: 2,
                    py: 1.5,
                    display: 'flex',
                    flexWrap: 'wrap',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    gap: 1.5,
                  }}
                >
                  <Typography
                    variant="body2"
                    sx={{ minWidth: 0, overflowWrap: 'anywhere' }}
                  >
                    {elicitation.message}
                  </Typography>
                  <ExternalLinkButton href={elicitation.url} variant="outlined">
                    Open {new URL(elicitation.url).host}
                  </ExternalLinkButton>
                </Box>
              ))}
              {!elicitations.length && (
                <Typography variant="body2" color="text.secondary">
                  No current approved link is available. Check the connection or
                  retry the request to obtain a fresh link.
                </Typography>
              )}
              {connection.reauthorize_url && (
                <Box>
                  <ExternalLinkButton href={connection.reauthorize_url}>
                    Account page ({new URL(connection.reauthorize_url).host})
                  </ExternalLinkButton>
                </Box>
              )}
            </Stack>
          )}
        </Box>
      )}
    </Box>
  );
}

export default function ChatConnections() {
  const theme = useTheme();
  const [searchParams] = useSearchParams();
  // Back to the conversation this was opened from, and only to the landing
  // when it was reached some other way.
  const backTo = chatReturnPath(searchParams.get(CHAT_RETURN_PARAM));
  const chatEnabled = useFeature('chat');
  const connectionsEnabled = useFeature('chat_connections');
  const enabled = chatEnabled && connectionsEnabled;
  const permissions = usePermissionState();
  const allowed =
    enabled && !permissions.loading && permissions.hasPermission('chat:use');
  const { connections, loading, error, checking, check, connect, disconnect } =
    useChatConnections(allowed);
  const connected = searchParams.get('connected');
  const connectError = searchParams.get('connect_error');

  if (permissions.loading) return <ConstellationSpinner />;
  if (!allowed)
    return <Alert severity="warning">Chat connections are unavailable.</Alert>;

  const groups = TIERS.map(({ tier, heading }) => ({
    tier,
    heading,
    items: connections.filter((item) => describeConnection(item).tier === tier),
  })).filter((group) => group.items.length > 0);

  return (
    <Box sx={{ ...pageContentSx, maxWidth: 1080 }}>
      <PageTitle>Chat connections | Seizu</PageTitle>
      <Button
        component={RouterLink}
        to={backTo}
        size="small"
        startIcon={<ArrowBackIcon />}
        sx={{ mb: 1 }}
      >
        Back to chat
      </Button>
      <Typography variant="h1">Chat connections</Typography>
      <Typography color="text.secondary" sx={{ mt: 1, maxWidth: '72ch' }}>
        Your accounts connected through external gateways. Status reflects the
        latest check or request; individual tools may require additional
        permissions.
      </Typography>
      <Stack spacing={1.5} sx={{ mt: 3, '&:empty': { display: 'none' } }}>
        {connected && !connectError && (
          <Alert severity="success">
            Connected {connected}. Check the connection to confirm access.
          </Alert>
        )}
        {connectError && (
          <Alert severity="error">
            {connectErrors[connectError] ??
              'Connecting failed. Try again, or ask an administrator.'}
          </Alert>
        )}
        {error && <Alert severity="error">{error}</Alert>}
      </Stack>
      {loading ? (
        <ConstellationSpinner />
      ) : !connections.length ? (
        <Paper variant="outlined" sx={{ mt: 4, px: 3, py: 4 }}>
          <Typography>No per-user gateways are configured.</Typography>
        </Paper>
      ) : (
        groups.map((group) => (
          <Box
            component="section"
            key={group.tier}
            aria-labelledby={`connections-${group.tier}`}
            sx={{ mt: 4 }}
          >
            <Typography
              id={`connections-${group.tier}`}
              variant="h4"
              component="h2"
              sx={{ mb: 1.5, display: 'flex', alignItems: 'baseline', gap: 1 }}
            >
              {group.heading}
              <Box
                component="span"
                sx={{ color: 'text.secondary', fontWeight: 400 }}
              >
                {group.items.length}
              </Box>
            </Typography>
            <Paper
              variant="outlined"
              sx={
                group.tier === 'action'
                  ? {
                      borderColor: alpha(theme.palette.warning.main, 0.45),
                      bgcolor: alpha(
                        theme.palette.warning.main,
                        theme.palette.mode === 'dark' ? 0.06 : 0.04,
                      ),
                    }
                  : undefined
              }
            >
              <Box
                component="ul"
                sx={{
                  listStyle: 'none',
                  m: 0,
                  p: 0,
                  '& > li + li': { borderTop: 1, borderColor: 'divider' },
                }}
              >
                {group.items.map((connection) => (
                  <ConnectionRow
                    key={connection.proxy_name}
                    connection={connection}
                    checking={checking}
                    onCheck={(name) => void check(name)}
                    onConnect={(name) => void connect(name)}
                    onDisconnect={(name) => void disconnect(name)}
                  />
                ))}
              </Box>
            </Paper>
          </Box>
        ))
      )}
    </Box>
  );
}
