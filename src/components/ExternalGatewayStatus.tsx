import { useState, type ReactNode } from 'react';
import { Alert, Box, Button, Paper, Stack, Typography } from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import { Link as RouterLink, useLocation } from 'react-router-dom';
import {
  ConnectionSignal,
  ExternalLinkButton,
  describeConnection,
  notConnected,
  sinceLabel,
  useToneColor,
  type ConnectionView,
} from 'src/components/connections';
import { useFeature } from 'src/features.context';
import {
  type ChatConnection,
  useChatConnections,
} from 'src/hooks/useChatConnections';
import { usePermissionState } from 'src/hooks/usePermissions';
import { chatConnectionsPath } from 'src/utils/chatPaths';

const CONNECTIONS_PATH = chatConnectionsPath(null);

/**
 * The tool an external toolset lists in place of its own when the gateway
 * asked for authentication: a placeholder, not something to call from here.
 */
export const AUTHENTICATE_TOOL_NAME = 'seizu_authenticate';

interface ExternalGatewayStatusProps {
  /** The proxy's configured name, as in `__external_<name>__`. */
  proxyName: string;
  /** The gateway refused to list its tools until it is authenticated. */
  authenticationRequired: boolean;
  /** Reload the tool listing, after a check that may have restored access. */
  onRefresh: () => void;
  /** The gateway's name back from a successful connection (`?connected=`). */
  connectedNotice: string | null;
}

/** What blocks the gateway, said as the thing to do about it. */
function headline(
  name: string,
  connection: ChatConnection | undefined,
): string {
  if (!connection) return `Seizu cannot authenticate to ${name}`;
  if (notConnected(connection)) return `Connect your ${name} account`;
  switch (connection.status) {
    case 'interaction_required':
      return `${name} is waiting for your approval`;
    case 'permission_denied':
      return `${name} denied your account access`;
    case 'service_authentication_failed':
      return `Seizu cannot authenticate to ${name}`;
    case 'unavailable':
      return `${name} is unavailable`;
    default:
      return connection.connectable
        ? `Reconnect your ${name} account`
        : `Reauthorize your ${name} account`;
  }
}

/**
 * The connection as this page sees it. A gateway that refused to list its
 * tools needs authentication whatever its last recorded status says.
 */
function viewFor(
  connection: ChatConnection | undefined,
  authenticationRequired: boolean,
): ConnectionView {
  const view = connection ? describeConnection(connection) : null;
  // Connected or unchecked is stale once the gateway has refused the listing.
  if (
    view &&
    (!authenticationRequired ||
      view.tier === 'action' ||
      view.tier === 'blocked')
  )
    return view;
  return {
    tier: 'action',
    tone: 'warning',
    label: 'Authentication required',
    absent: false,
    guidance: connection
      ? connection.connectable
        ? 'The gateway asked for authentication when listing its tools. Connect again to restore access.'
        : 'The gateway asked for authentication when listing its tools. Reauthorize your account through the gateway, then check the connection.'
      : 'The gateway asked for authentication when listing its tools, and it does not connect per user. Ask an administrator to check its credentials.',
  };
}

function Observed({ at }: { at: string | null }) {
  return at ? (
    <Box component="time" dateTime={at} title={new Date(at).toLocaleString()}>
      Last observed {sinceLabel(at)}
    </Box>
  ) : (
    <>Never observed</>
  );
}

function StatusLine({
  view,
  observedAt,
  children,
}: {
  view: ConnectionView;
  observedAt: string | null | undefined;
  children?: ReactNode;
}) {
  const color = useToneColor(view.tone);
  return (
    <Typography variant="body2" component="p" color="text.secondary">
      <Box component="span" sx={{ color, fontWeight: 600 }}>
        {view.label}
      </Box>
      {observedAt !== undefined && (
        <>
          <Box component="span" aria-hidden="true" sx={{ mx: 1 }}>
            ·
          </Box>
          <Observed at={observedAt} />
        </>
      )}
      {children}
    </Typography>
  );
}

/**
 * An external toolset's connection, shown where its tools would be. When the
 * gateway will not list them, this is the page's main content and carries the
 * way to fix it; otherwise it is one quiet line naming the connection.
 */
export default function ExternalGatewayStatus({
  proxyName,
  authenticationRequired,
  onRefresh,
  connectedNotice,
}: ExternalGatewayStatusProps) {
  const theme = useTheme();
  const location = useLocation();
  const permissions = usePermissionState();
  const chatEnabled = useFeature('chat');
  const connectionsEnabled = useFeature('chat_connections');
  const enabled =
    chatEnabled &&
    connectionsEnabled &&
    !permissions.loading &&
    permissions.hasPermission('chat:use');
  const { connections, loading, error, checking, check, connect } =
    useChatConnections(enabled);
  const connection = connections.find((item) => item.proxy_name === proxyName);
  const view = viewFor(connection, authenticationRequired);
  const busy = checking === proxyName;
  const locked = checking !== null;
  // Which of this panel's requests is in flight, so only its button says so.
  const [pending, setPending] = useState<'check' | 'connect' | null>(null);

  // Waits for the user's connection before saying what to do, so a gateway
  // that only needs a click never flashes "ask an administrator" first.
  if (enabled && loading) return null;

  const notice = connectedNotice === proxyName && (
    <Alert severity="success" sx={{ mb: 2 }}>
      Connected {proxyName}. Its tools are listed below.
    </Alert>
  );

  if (!authenticationRequired) {
    if (!connection) return notice || null;
    return (
      <>
        {notice}
        <Box
          sx={{
            display: 'flex',
            alignItems: 'center',
            flexWrap: 'wrap',
            columnGap: 1.5,
            rowGap: 0.5,
            mb: 2,
          }}
        >
          <ConnectionSignal tone={view.tone} absent={view.absent} busy={busy} />
          <StatusLine view={view} observedAt={connection.observed_at} />
          <Button
            component={RouterLink}
            to={CONNECTIONS_PATH}
            size="small"
            sx={{ ml: 'auto' }}
          >
            Manage connection
          </Button>
        </Box>
      </>
    );
  }

  const returnTo = `${location.pathname}${location.search}`;
  const reauthorizeUrl =
    connection && !connection.connectable ? connection.reauthorize_url : null;
  const canCheck =
    connection !== undefined &&
    (!connection.connectable || Boolean(connection.has_grant));

  let primary: ReactNode = null;
  if (connection?.connectable) {
    primary = (
      <Button
        variant="contained"
        size="large"
        disabled={locked}
        onClick={() => {
          setPending('connect');
          void connect(proxyName, returnTo);
        }}
      >
        {busy && pending === 'connect'
          ? 'Connecting…'
          : connection.has_grant
            ? `Reconnect ${proxyName}`
            : `Connect ${proxyName}`}
      </Button>
    );
  } else if (connection?.status === 'interaction_required') {
    primary = (
      <Button
        variant="contained"
        size="large"
        component={RouterLink}
        to={CONNECTIONS_PATH}
      >
        Review the request
      </Button>
    );
  } else if (reauthorizeUrl) {
    primary = (
      <ExternalLinkButton href={reauthorizeUrl} variant="contained">
        Reauthorize
      </ExternalLinkButton>
    );
  }

  return (
    <>
      {notice}
      {error && (
        <Alert severity="error" sx={{ mb: 2 }}>
          {error}
        </Alert>
      )}
      <Paper
        variant="outlined"
        component="section"
        aria-labelledby="gateway-connection-heading"
        sx={{
          display: 'grid',
          gridTemplateColumns: '12px minmax(0, 1fr)',
          columnGap: 2.5,
          maxWidth: 880,
          px: { xs: 2.5, sm: 4 },
          py: { xs: 3, sm: 4 },
          borderColor: alpha(theme.palette.warning.main, 0.45),
          bgcolor: alpha(
            theme.palette.warning.main,
            theme.palette.mode === 'dark' ? 0.06 : 0.04,
          ),
        }}
      >
        <Box sx={{ pt: '10px' }}>
          <ConnectionSignal tone={view.tone} absent={view.absent} busy={busy} />
        </Box>
        <Box sx={{ minWidth: 0, maxWidth: '72ch' }}>
          <Typography
            id="gateway-connection-heading"
            variant="h3"
            component="h2"
            sx={{ overflowWrap: 'anywhere' }}
          >
            {headline(proxyName, connection)}
          </Typography>
          <Box sx={{ mt: 0.75 }}>
            <StatusLine view={view} observedAt={connection?.observed_at} />
          </Box>
          {view.guidance && (
            <Typography sx={{ mt: 2 }}>{view.guidance}</Typography>
          )}
          {(primary || canCheck || connection) && (
            <Stack
              direction="row"
              spacing={1.5}
              useFlexGap
              sx={{
                mt: 3,
                alignItems: 'center',
                flexWrap: 'wrap',
                '& .MuiButton-root': { whiteSpace: 'nowrap' },
              }}
            >
              {primary}
              {canCheck && (
                <Button
                  disabled={locked}
                  onClick={() => {
                    setPending('check');
                    void check(proxyName).then(onRefresh);
                  }}
                >
                  {busy && pending === 'check'
                    ? 'Checking…'
                    : 'Check connection'}
                </Button>
              )}
              {connection && (
                <Button component={RouterLink} to={CONNECTIONS_PATH}>
                  All connections
                </Button>
              )}
            </Stack>
          )}
        </Box>
      </Paper>
    </>
  );
}
