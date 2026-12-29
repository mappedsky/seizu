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

  it('tells what a line comment covers from what follows it', () => {
    const inside = 'RETURN 1 // comment + 2';
    const outside = 'RETURN 1 // comment\n+ 2';
    expect(shown(inside, outside)).toBe(
      '1 [-// comment + 2-] {+// comment\n+ 2+}',
    );
    expect(diffQueries(outside, 'RETURN 1  // comment  \r\n\n  + 2')).toEqual(
      [],
    );
    // Not comments: a URL in quotes, or slashes in a block comment.
    expect(shown("RETURN 'http://x', 1", "RETURN 'http://x',\n 2")).toBe(
      "'http://x', [-1-] {+2+}".replace("'http://x'", "RETURN 'http://x'"),
    );
    expect(shown('/* http://x */ RETURN 1', '/* http://x */\nRETURN 2')).toBe(
      'RETURN [-1-] {+2+}',
    );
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
