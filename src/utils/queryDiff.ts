/** One stretch of a query compared with the version before it. */
export interface QueryChange {
  /** `gap` stands for unchanged text left out between two changes. */
  kind: 'same' | 'added' | 'removed' | 'gap';
  text: string;
}

interface Token {
  text: string;
  /** What separates it from the token before: a line comment ends its line. */
  space: '' | ' ' | '\n';
}

type Op = Token & { kind: 'same' | 'added' | 'removed' };

// Quoted text, comments, dotted names and numbers, or a single other character.
const TOKEN =
  /(\s*)('(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`[^`]*`|\/\/[^\r\n]*?(?=[ \t]*(?:[\r\n]|$))|\/\*[\s\S]*?\*\/|[\w$]+(?:\.[\w$]+)*|\S)/g;

/** Edits taking more comparisons than this are not worked out. */
const MAX_COMPARISONS = 250_000;
/** Versions sharing less than this read better whole than as changes. */
const MIN_SHARED = 0.4;
/** An unchanged stretch this short is shown rather than elided. */
const MAX_INLINE_GAP = 3;

function tokenize(query: string): Token[] {
  let afterLineComment = false;
  return Array.from(query.matchAll(TOKEN), ([, space, text]) => {
    const token: Token = {
      text,
      space: afterLineComment ? '\n' : space ? ' ' : '',
    };
    afterLineComment = text.startsWith('//');
    return token;
  });
}

/** The edits turning `before` into `after`, or null when better shown whole. */
function compare(before: Token[], after: Token[]): Op[] | null {
  // What matches at either end is set aside, so that only the stretch that
  // was edited counts towards the limit.
  const shortest = Math.min(before.length, after.length);
  let head = 0;
  while (head < shortest && before[head].text === after[head].text) head++;
  let tail = 0;
  while (
    tail < shortest - head &&
    before[before.length - 1 - tail].text ===
      after[after.length - 1 - tail].text
  ) {
    tail++;
  }
  const from = before.slice(head, before.length - tail);
  const to = after.slice(head, after.length - tail);

  const rows = from.length;
  const cols = to.length;
  if (rows * cols > MAX_COMPARISONS) return null;
  // shared[i][j]: the longest common subsequence of from[i:] and to[j:].
  const shared = Array.from({ length: rows + 1 }, () =>
    new Array<number>(cols + 1).fill(0),
  );
  for (let i = rows - 1; i >= 0; i--) {
    for (let j = cols - 1; j >= 0; j--) {
      shared[i][j] =
        from[i].text === to[j].text
          ? shared[i + 1][j + 1] + 1
          : Math.max(shared[i + 1][j], shared[i][j + 1]);
    }
  }
  const longest = Math.max(before.length, after.length);
  if (head + tail + shared[0][0] < MIN_SHARED * longest) return null;

  const same = (token: Token): Op => ({ ...token, kind: 'same' });
  const ops = after.slice(0, head).map(same);
  let i = 0;
  let j = 0;
  while (i < rows || j < cols) {
    if (i < rows && j < cols && from[i].text === to[j].text) {
      ops.push(same(to[j]));
      i++;
      j++;
    } else if (
      i < rows &&
      (j === cols || shared[i + 1][j] >= shared[i][j + 1])
    ) {
      ops.push({ ...from[i++], kind: 'removed' });
    } else {
      ops.push({ ...to[j++], kind: 'added' });
    }
  }
  return ops.concat(after.slice(after.length - tail).map(same));
}

/**
 * Where to start showing the text leading up to a change: its nearest word.
 * After a closing bracket the change is a clause of its own and needs none.
 */
function contextStart(ops: Op[], change: number, floor: number): number {
  if (/^[)\]}]$/.test(ops[change - 1].text)) return change;
  for (let i = change - 1; i >= Math.max(floor, change - 3); i--) {
    if (/^[\w`]/.test(ops[i].text)) return i;
  }
  return Math.max(floor, change - 1);
}

/**
 * What changed between two versions of a query, with the word before each
 * change for context. Whitespace is ignored outside quotes and comments, so an
 * empty list means the same query. The text holds a newline where a line comment
 * ends. Null means the versions are better shown whole. With `whole`, the
 * unchanged text is kept rather than elided.
 */
export function diffQueries(
  before: string,
  after: string,
  { whole = false }: { whole?: boolean } = {},
): QueryChange[] | null {
  const ops = compare(tokenize(before), tokenize(after));
  if (!ops) return null;

  const changes: QueryChange[] = [];
  const push = (op: Op) => {
    const last = changes.at(-1);
    if (last?.kind === op.kind) {
      last.text += op.space + op.text;
    } else {
      // A space between two stretches belongs to neither's marking.
      if (last && last.kind !== 'gap' && op.space)
        changes.push({ kind: 'same', text: op.space });
      changes.push({ kind: op.kind, text: op.text });
    }
  };

  if (whole) {
    ops.forEach(push);
    return changes;
  }

  let shown = 0;
  ops.forEach((op, index) => {
    if (op.kind === 'same') return;
    if (index > shown) {
      const inline = changes.length > 0 && index - shown <= MAX_INLINE_GAP;
      const start = inline ? shown : contextStart(ops, index, shown);
      if (changes.length > 0 && start > shown) {
        changes.push({ kind: 'gap', text: ' … ' });
      }
      ops.slice(start, index).forEach(push);
    }
    push(op);
    shown = index + 1;
  });
  return changes;
}
