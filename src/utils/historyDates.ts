const DAY_MS = 86_400_000;

/** Whole calendar days between two moments, in the viewer's time zone. */
function daysBetween(from: Date, to: Date): number {
  const start = new Date(from.getFullYear(), from.getMonth(), from.getDate());
  const end = new Date(to.getFullYear(), to.getMonth(), to.getDate());
  // Rounded, since a day the clocks change on is not 24 hours long.
  return Math.round((end.getTime() - start.getTime()) / DAY_MS);
}

/** The heading a moment is listed under in a newest-first history. */
export function dayGroup(iso: string, now = new Date()): string {
  const days = daysBetween(new Date(iso), now);
  if (days <= 0) return 'Today';
  if (days === 1) return 'Yesterday';
  return days < 7 ? 'Last 7 days' : 'Older';
}

/**
 * A moment as briefly as it can be told: the time alone today and yesterday
 * under their headings, the date with it this year, the full date before.
 */
export function shortTime(
  iso: string,
  { under, now = new Date() }: { under?: string; now?: Date } = {},
): string {
  const date = new Date(iso);
  const group = dayGroup(iso, now);
  const time = { hour: 'numeric', minute: '2-digit' } as const;
  if (group === 'Today' || (group === 'Yesterday' && under === group)) {
    return date.toLocaleTimeString(undefined, time);
  }
  const sameYear = date.getFullYear() === now.getFullYear();
  return date.toLocaleString(undefined, {
    month: 'short',
    day: 'numeric',
    ...(sameYear ? time : { year: 'numeric' }),
  });
}
