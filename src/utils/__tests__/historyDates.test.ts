import { dayGroup, shortTime } from 'src/utils/historyDates';

// Local times, as the grouping is by the viewer's calendar.
const now = new Date(2026, 11, 29, 9, 0);
const at = (month: number, day: number, hour = 23, year = 2026) =>
  new Date(year, month - 1, day, hour, 5).toISOString();

describe('dayGroup', () => {
  it('groups by calendar day, not by hours elapsed', () => {
    expect(dayGroup(at(12, 29, 0), now)).toBe('Today');
    expect(dayGroup(at(12, 28), now)).toBe('Yesterday');
    expect(dayGroup(at(12, 27), now)).toBe('Last 7 days');
    expect(dayGroup(at(12, 23, 0), now)).toBe('Last 7 days');
    expect(dayGroup(at(12, 22), now)).toBe('Older');
  });

  it('keeps a clock slightly ahead of ours under today', () => {
    expect(dayGroup(at(12, 30, 0), now)).toBe('Today');
  });
});

describe('shortTime', () => {
  it('leaves out what the heading already says', () => {
    expect(shortTime(at(12, 29, 8), { now })).not.toMatch(/29/);
    expect(shortTime(at(12, 28), { under: 'Yesterday', now })).not.toMatch(
      /28/,
    );
    expect(shortTime(at(12, 28), { under: 'Today', now })).toMatch(/28/);
    expect(shortTime(at(12, 20), { under: 'Older', now })).toMatch(/20/);
    expect(shortTime(at(12, 20, 1, 2025), { now })).toMatch(/2025/);
  });
});
