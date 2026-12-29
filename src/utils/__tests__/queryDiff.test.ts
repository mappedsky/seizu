import { diffQueries } from 'src/utils/queryDiff';

/** Changes as one line: [-removed-], {+added+}. */
function shown(before: string, after: string): string | null {
  const changes = diffQueries(before, after);
  if (!changes) return null;
  return changes
    .map(({ kind, text }) =>
      kind === 'added'
        ? `{+${text}+}`
        : kind === 'removed'
          ? `[-${text}-]`
          : text,
    )
    .join('');
}

describe('diffQueries', () => {
  it.each([
    ['RETURN c LIMIT 25', 'RETURN c LIMIT 50', 'LIMIT [-25-] {+50+}'],
    [
      'MATCH (c:CVE) RETURN c',
      'MATCH (c:CVE) RETURN c LIMIT 25',
      'c {+LIMIT 25+}',
    ],
    [
      'MATCH (c:CVE) RETURN c LIMIT 25',
      'MATCH (c:CVE) RETURN c',
      'c [-LIMIT 25-]',
    ],
    [
      'MATCH (c:CVE) RETURN c LIMIT 25',
      "MATCH (c:CVE) WHERE c.severity = 'VERY HIGH' RETURN c.id LIMIT 25",
      "{+WHERE c.severity = 'VERY HIGH'+} RETURN [-c-] {+c.id+}",
    ],
    [
      'MATCH (a:Host) WHERE a.up = true RETURN a LIMIT 5',
      'MATCH (a:Node) WHERE a.up = true RETURN a LIMIT 9',
      'a:[-Host-]{+Node+} … LIMIT [-5-] {+9+}',
    ],
  ])('shows what changed from %s to %s', (before, after, expected) => {
    expect(shown(before, after)).toBe(expected);
  });

  it('ignores whitespace outside quotes', () => {
    expect(diffQueries('MATCH (n) RETURN n', 'MATCH (n)\n  RETURN n')).toEqual(
      [],
    );
    expect(diffQueries("RETURN 'a b'", "RETURN 'a  b'")).not.toEqual([]);
  });

  it('gives up on versions with little in common, or too long to compare', () => {
    expect(
      diffQueries('MATCH (c:CVE) RETURN c', 'CALL db.labels() YIELD label'),
    ).toBeNull();
    const rewritten = (name: string) =>
      Array.from({ length: 600 }, (_, i) => `${name}${i} AND`).join(' ');
    expect(diffQueries(rewritten('a'), rewritten('b'))).toBeNull();
  });

  it('finds an edit in a query of any length', () => {
    const words = (length: number) =>
      Array.from({ length }, (_, i) => `n${i}`).join(' ');
    const long = words(5000);
    expect(shown(`${long} LIMIT 25`, `${long} LIMIT 50`)).toBe(
      'LIMIT [-25-] {+50+}',
    );
    // Edits far apart are compared across all that lies between them.
    expect(shown(`LIMIT 1 ${words(400)}`, `LIMIT 2 ${words(400)} z`)).toBe(
      'LIMIT [-1-] {+2+} … n399 {+z+}',
    );
    expect(diffQueries(`LIMIT 1 ${long}`, `LIMIT 2 ${long} z`)).toBeNull();
  });

  it('keeps the unchanged text when asked for the whole query', () => {
    expect(
      diffQueries('MATCH (n) RETURN n LIMIT 5', 'MATCH (n) RETURN n LIMIT 9', {
        whole: true,
      })
        ?.map((change) => change.text)
        .join(''),
    ).toBe('MATCH (n) RETURN n LIMIT 5 9');
  });
});
