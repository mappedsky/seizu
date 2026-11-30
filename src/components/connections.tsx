/**
 * The shared vocabulary for a user's external gateway connections: what each
 * state is called, who has to act on it, and the mark that shows it. Chat
 * Connections and an external toolset's page describe a gateway the same way.
 */
import type { ReactNode } from 'react';
import { Box, Button } from '@mui/material';
import { alpha, useTheme } from '@mui/material/styles';
import OpenInNewIcon from '@mui/icons-material/OpenInNew';
import type {
  ChatConnection,
  ConnectionStatus,
} from 'src/hooks/useChatConnections';

export const labels: Record<ConnectionStatus, string> = {
  unknown: 'Not checked',
  connected: 'Connected',
  authorization_required: 'Reauthorization required',
  interaction_required: 'User interaction required',
  service_authentication_failed: 'Service authentication failed',
  permission_denied: 'Access denied',
  unavailable: 'Unavailable',
};

/**
 * Which group a gateway is filed under, in page order: who has to act on it
 * decides where it sits, so the ones waiting on this user come first.
 */
export type Tier = 'action' | 'blocked' | 'connected' | 'unchecked';

export const TIERS: readonly { tier: Tier; heading: string }[] = [
  { tier: 'action', heading: 'Needs your action' },
  { tier: 'blocked', heading: 'Not working' },
  { tier: 'connected', heading: 'Connected' },
  { tier: 'unchecked', heading: 'Not checked' },
];

export type Tone = 'success' | 'warning' | 'error' | 'primary' | 'neutral';

export interface ConnectionView {
  tier: Tier;
  tone: Tone;
  label: string;
  /** Drawn as a ring rather than a dot: nothing is there to report on yet. */
  absent: boolean;
  guidance: string | null;
}

export function notConnected(connection: ChatConnection): boolean {
  return Boolean(connection.connectable && !connection.has_grant);
}

export function describeConnection(connection: ChatConnection): ConnectionView {
  if (notConnected(connection))
    return {
      tier: 'action',
      tone: 'primary',
      label: 'Not connected',
      absent: true,
      guidance:
        'Connect your account so Seizu can use this gateway as you, including in scheduled runs.',
    };
  const label = labels[connection.status];
  switch (connection.status) {
    case 'connected':
      return {
        tier: 'connected',
        tone: 'success',
        label,
        absent: false,
        guidance: null,
      };
    case 'authorization_required':
      return {
        tier: 'action',
        tone: 'warning',
        label,
        absent: false,
        guidance: connection.connectable
          ? 'The gateway no longer accepts your connection, or one of its services needs your consent. Connect again.'
          : 'Reauthorize your account through the gateway, then check the connection.',
      };
    case 'interaction_required':
      return {
        tier: 'action',
        tone: 'warning',
        label,
        absent: false,
        guidance:
          'The gateway requested an external interaction. Review the destination before opening it. Nothing has been accepted automatically. After completing it, retry your request.',
      };
    case 'permission_denied':
      return {
        tier: 'action',
        tone: 'error',
        label,
        absent: false,
        guidance:
          'The gateway denied access. Check your upstream account’s permissions.',
      };
    case 'service_authentication_failed':
      return {
        tier: 'blocked',
        tone: 'error',
        label,
        absent: false,
        guidance:
          'Ask an administrator to check Seizu’s gateway service authentication.',
      };
    case 'unavailable':
      return {
        tier: 'blocked',
        tone: 'neutral',
        label,
        absent: false,
        guidance: null,
      };
    default:
      return {
        tier: 'unchecked',
        tone: 'neutral',
        label,
        absent: true,
        guidance: null,
      };
  }
}

const relativeTime = new Intl.RelativeTimeFormat(undefined, {
  numeric: 'auto',
});

const UNITS: readonly [Intl.RelativeTimeFormatUnit, number][] = [
  ['day', 86_400_000],
  ['hour', 3_600_000],
  ['minute', 60_000],
];

/** "3 hours ago", or "just now" inside a minute. */
export function sinceLabel(iso: string): string {
  const elapsed = new Date(iso).getTime() - Date.now();
  for (const [unit, ms] of UNITS) {
    if (Math.abs(elapsed) >= ms)
      return relativeTime.format(Math.round(elapsed / ms), unit);
  }
  return 'just now';
}

export function useToneColor(tone: Tone): string {
  const theme = useTheme();
  return tone === 'neutral'
    ? theme.palette.text.secondary
    : theme.palette[tone].main;
}

/**
 * The gateway's state as one mark: a dot in the state's color, a ring when
 * there is nothing to report yet, pulsing while a request about it is in
 * flight. The status text beside it carries the meaning.
 */
export function ConnectionSignal({
  tone,
  absent,
  busy,
}: {
  tone: Tone;
  absent: boolean;
  busy: boolean;
}) {
  const color = useToneColor(tone);
  return (
    <Box
      component="span"
      aria-hidden="true"
      sx={{
        borderRadius: '50%',
        boxSizing: 'border-box',
        display: 'block',
        height: 12,
        width: 12,
        ...(absent ? { border: `2px solid ${color}` } : { bgcolor: color }),
        ...(busy && {
          '@keyframes connectionPulse': {
            '0%': { boxShadow: `0 0 0 0 ${alpha(color, 0.55)}` },
            '100%': { boxShadow: `0 0 0 10px ${alpha(color, 0)}` },
          },
          animation:
            'connectionPulse 1.6s cubic-bezier(0.16, 1, 0.3, 1) infinite',
          '@media (prefers-reduced-motion: reduce)': { animation: 'none' },
        }),
      }}
    />
  );
}

export function ExternalLinkButton({
  href,
  variant = 'text',
  children,
}: {
  href: string;
  variant?: 'text' | 'outlined' | 'contained';
  children: ReactNode;
}) {
  return (
    <Button
      component="a"
      href={href}
      target="_blank"
      rel="noopener noreferrer"
      variant={variant}
      endIcon={<OpenInNewIcon fontSize="small" />}
    >
      {children}
    </Button>
  );
}
