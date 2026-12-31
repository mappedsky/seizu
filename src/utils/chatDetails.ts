/** One step as the `plan` entry lists it.
 *
 * `status` is set only for what no `step` entry reports: `skipped`, and
 * `expanded`, a step replaced by the ones whose `parent_id` names it.
 */
export type PlanStepData = {
  id: string;
  goal: string;
  depends_on: string[];
  status?: string;
  parent_id?: string;
};

// 'routing' | 'plan' | 'step' | 'verify' are emitted by the chat orchestrator
// (plan->dispatch->verify); 'subagent' wraps a delegated run (e.g. sandbox) whose
// inner tool calls are carried in `children`; the rest come from the single-agent path.
export type SeizuChatDetail = {
  kind:
    | 'thinking'
    | 'skill'
    | 'tool'
    | 'routing'
    | 'plan'
    | 'step'
    | 'verify'
    | 'subagent';
  title: string;
  status?: string;
  arguments?: string;
  body?: string;
  step_id?: string;
  // Stable ID emitted alongside the event data so child events can reference
  // this entry as their parent without needing the SSE-level event id.
  detail_id?: string;
  // ID of the parent detail entry; the frontend groups this as a child of that
  // entry. Legacy flat-grouping mechanism, kept for messages persisted before
  // subagent details carried their rows inline in `children`.
  parent_id?: string;
  // Inner rows of a subagent run, rendered nested under this entry.
  children?: SeizuChatDetail[];
  // A plan's steps, in plan order.
  steps?: PlanStepData[];
  route?: string;
  elicitation_ids?: string[];
  elicitation_resumed?: boolean;
};

const KNOWN_DETAIL_KINDS = [
  'thinking',
  'skill',
  'tool',
  'routing',
  'plan',
  'step',
  'verify',
  'subagent',
] as const;

function parsePlanStep(raw: unknown): PlanStepData | null {
  if (typeof raw !== 'object' || raw === null) return null;
  const step = raw as Record<string, unknown>;
  if (typeof step.id !== 'string' || typeof step.goal !== 'string') return null;
  return {
    id: step.id,
    goal: step.goal,
    depends_on: Array.isArray(step.depends_on)
      ? step.depends_on.filter((dep): dep is string => typeof dep === 'string')
      : [],
    status: typeof step.status === 'string' ? step.status : undefined,
    parent_id: typeof step.parent_id === 'string' ? step.parent_id : undefined,
  };
}

export function parseDetail(raw: unknown): SeizuChatDetail | null {
  if (
    typeof raw !== 'object' ||
    raw === null ||
    !('title' in raw) ||
    typeof raw.title !== 'string'
  ) {
    return null;
  }
  const detail = raw as Record<string, unknown>;
  const kind =
    typeof detail.kind === 'string' &&
    (KNOWN_DETAIL_KINDS as readonly string[]).includes(detail.kind)
      ? (detail.kind as SeizuChatDetail['kind'])
      : 'tool';
  const str = (key: string): string | undefined =>
    typeof detail[key] === 'string' ? (detail[key] as string) : undefined;
  const children = Array.isArray(detail.children)
    ? detail.children
        .map(parseDetail)
        .filter((child): child is SeizuChatDetail => child !== null)
    : undefined;
  const steps = Array.isArray(detail.steps)
    ? detail.steps
        .map(parsePlanStep)
        .filter((step): step is PlanStepData => step !== null)
    : undefined;
  return {
    kind,
    title: detail.title as string,
    status: str('status'),
    arguments: str('arguments'),
    body: str('body'),
    step_id: str('step_id'),
    route: str('route'),
    steps,
    detail_id: str('detail_id'),
    parent_id: str('parent_id'),
    elicitation_ids: Array.isArray(detail.elicitation_ids)
      ? detail.elicitation_ids.filter(
          (id): id is string => typeof id === 'string',
        )
      : undefined,
    elicitation_resumed: detail.elicitation_resumed === true,
    children: children && children.length > 0 ? children : undefined,
  };
}

export function detailsEqual(
  previous: readonly SeizuChatDetail[],
  next: readonly SeizuChatDetail[],
): boolean {
  if (previous.length !== next.length) return false;
  return previous.every((detail, index) => {
    const candidate = next[index];
    return (
      detail.kind === candidate.kind &&
      detail.title === candidate.title &&
      detail.status === candidate.status &&
      detail.arguments === candidate.arguments &&
      detail.body === candidate.body &&
      detail.step_id === candidate.step_id &&
      detail.detail_id === candidate.detail_id &&
      detail.parent_id === candidate.parent_id &&
      detail.route === candidate.route &&
      JSON.stringify(detail.steps) === JSON.stringify(candidate.steps) &&
      detailsEqual(detail.children ?? [], candidate.children ?? [])
    );
  });
}

export type DetailNode = { detail: SeizuChatDetail; children: DetailNode[] };

// Wrap a detail (and its inline children, recursively) as a node. A subagent's
// children carry their own children in turn, so the tree can be arbitrarily deep
// (e.g. step -> subagent -> inner tool calls).
function toDetailNode(detail: SeizuChatDetail): DetailNode {
  return { detail, children: (detail.children ?? []).map(toDetailNode) };
}

/** Fold the detail stream into nodes, in arrival order.
 *
 * Entries are upserted by detail_id, since the AI SDK can append a "running"
 * and a "completed" frame as separate parts. A subagent carries its inner rows
 * in `children`; messages persisted before that carry them flat, naming their
 * parent in `parent_id`.
 */
function toNodes(details: readonly SeizuChatDetail[]): DetailNode[] {
  const byId = new Map<string, DetailNode>();
  const nodes: DetailNode[] = [];
  for (const detail of details) {
    const existing = detail.detail_id ? byId.get(detail.detail_id) : undefined;
    if (existing) {
      existing.detail = detail;
      if (detail.children && detail.children.length > 0) {
        existing.children = detail.children.map(toDetailNode);
      }
      continue;
    }
    const node = toDetailNode(detail);
    nodes.push(node);
    if (detail.detail_id) byId.set(detail.detail_id, node);
  }
  return nodes.filter((node) => {
    const parent = node.detail.parent_id
      ? byId.get(node.detail.parent_id)
      : undefined;
    if (!parent || parent === node) return true;
    parent.children.push(node);
    return false;
  });
}

export type StepState =
  | 'waiting'
  | 'running'
  | 'retrying'
  | 'checking'
  | 'unchecked'
  | 'awaiting'
  | 'done'
  | 'failed'
  | 'skipped'
  | 'stopped'
  | 'split';

export type TurnStep = {
  id: string;
  /** Its number in the plan: `2`, or `2.1` for part of a step that was split. */
  number: string;
  nested: boolean;
  goal: string;
  state: StepState;
  /** Numbers of the steps this one waits for. */
  after: string[];
  /** What the step returned, or why it could not run. */
  result?: string;
  check?: { passed: boolean; reason?: string };
  /** How many steps a split step became. */
  parts: number;
  calls: number;
  latestCall?: string;
  thoughts: number;
};

export type DetailGroup = {
  key: string;
  /** The step the entries belong to; absent for the turn's own. */
  step?: TurnStep;
  nodes: DetailNode[];
};

export type TurnDetails = {
  steps: TurnStep[];
  /** How the turn is being answered when it has no plan. */
  direct: {
    title: string;
    state: StepState;
    reason?: string;
    calls: number;
    latestCall?: string;
    thoughts: number;
  } | null;
  diagnostics?: string;
  calls: DetailGroup[];
  callCount: number;
  thoughts: DetailGroup[];
  thoughtCount: number;
  summary: string;
};

/** The step being worked on, which the Plan tab keeps in view. */
export function activeStep(turn: TurnDetails): TurnStep | undefined {
  return turn.steps.find((step) => ACTIVE_STATES.has(step.state));
}

const ACTIVE_STATES: ReadonlySet<StepState> = new Set([
  'running',
  'retrying',
  'checking',
]);
const CALL_KINDS: ReadonlySet<SeizuChatDetail['kind']> = new Set([
  'tool',
  'skill',
  'subagent',
]);
const DIAGNOSTICS_MARK = 'Plan diagnostics: ';

/** A call's title split into what it is and what it ran. */
export function callName(title: string): { kind: string; name: string } {
  const [, kind = 'Tool', name = title] =
    /^(Tool|Skill|Sandbox): ([\s\S]+)$/.exec(title) ?? [];
  return { kind, name };
}

export function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? '' : 's'}`;
}

function stepState(
  planned: PlanStepData,
  entry: SeizuChatDetail | undefined,
  verify: SeizuChatDetail | undefined,
  live: boolean,
): StepState {
  if (planned.status === 'expanded') return 'split';
  // A retry supersedes the last attempt's verdict, which then says why the
  // step is running again but nothing about the result it comes back with.
  const superseded = verify?.status === 'superseded';
  const rejected =
    verify !== undefined && verify.status !== 'completed' && !superseded;
  if (planned.status === 'skipped') return rejected ? 'failed' : 'skipped';
  switch (entry?.status) {
    case undefined:
      return 'waiting';
    case 'running':
      if (!live) return 'stopped';
      return rejected || superseded ? 'retrying' : 'running';
    case 'awaiting':
    case 'pending':
      return 'awaiting';
    case 'skipped':
      return rejected ? 'failed' : 'skipped';
    case 'completed':
      if (rejected) return 'failed';
      // Every result gets a verdict, so an ended turn without one was paused or
      // stopped before the check, which may still reject it.
      if (verify === undefined || superseded) {
        return live ? 'checking' : 'unchecked';
      }
      return 'done';
    default:
      return 'failed';
  }
}

/** The plan's steps, or the steps that reported themselves when it lists none. */
function plannedSteps(nodes: DetailNode[]): PlanStepData[] {
  const plan = nodes.findLast((node) => node.detail.kind === 'plan')?.detail;
  const steps = [...(plan?.steps ?? [])];
  const known = new Set(steps.map((step) => step.id));
  for (const { detail } of nodes) {
    if (detail.kind !== 'step') continue;
    const id = detail.step_id ?? detail.title;
    if (known.has(id)) continue;
    known.add(id);
    steps.push({
      id,
      goal: detail.title.replace(/^Step: /, ''),
      depends_on: [],
    });
  }
  return steps;
}

/** Number steps as the reader counts them: a split step's parts count under it. */
function stepNumbers(steps: PlanStepData[]): Map<string, string> {
  const ids = new Set(steps.map((step) => step.id));
  const numbers = new Map<string, string>();
  const parts = new Map<string, number>();
  let top = 0;
  for (const step of steps) {
    const parent = step.parent_id ? numbers.get(step.parent_id) : undefined;
    if (step.parent_id && parent && ids.has(step.parent_id)) {
      const part = (parts.get(step.parent_id) ?? 0) + 1;
      parts.set(step.parent_id, part);
      numbers.set(step.id, `${parent}.${part}`);
    } else {
      top += 1;
      numbers.set(step.id, String(top));
    }
  }
  return numbers;
}

/** File entries by the step they name, never by arrival: steps run in parallel.
 *
 * The turn's own entries sit before the steps, or after them when they arrived
 * once a step had begun, which is where writing the answer happens.
 */
function groupBySteps(
  nodes: DetailNode[],
  steps: TurnStep[],
  wanted: (kind: SeizuChatDetail['kind']) => boolean,
): DetailGroup[] {
  const before: DetailNode[] = [];
  const after: DetailNode[] = [];
  const byStep = new Map<string, DetailNode[]>(
    steps.map((step) => [step.id, []]),
  );
  let begun = false;
  for (const node of nodes) {
    const { detail } = node;
    if (detail.kind === 'step') begun = true;
    if (!wanted(detail.kind)) continue;
    const owner = detail.step_id ? byStep.get(detail.step_id) : undefined;
    (owner ?? (begun ? after : before)).push(node);
  }
  return [
    { key: 'before', nodes: before },
    ...steps.map((step) => ({
      key: `step:${step.id}`,
      step,
      nodes: byStep.get(step.id) ?? [],
    })),
    { key: 'after', nodes: after },
  ].filter((group) => group.nodes.length > 0);
}

const countNodes = (groups: DetailGroup[]): number =>
  groups.reduce((total, group) => total + group.nodes.length, 0);

function planSummary(steps: TurnStep[], live: boolean): string {
  // A split step is its parts, so it is not counted beside them.
  const work = steps.filter((step) => step.state !== 'split');
  const count = (state: StepState) =>
    work.filter((step) => step.state === state).length;
  const parts = [
    `${count('done')} of ${plural(work.length, 'step')} done`,
    ...(['failed', 'skipped'] as const)
      .filter((state) => count(state) > 0)
      .map((state) => `${count(state)} ${state}`),
  ];
  if (count('unchecked') > 0) {
    parts.push(`${count('unchecked')} not checked yet`);
  }
  if (count('awaiting') > 0) parts.push('waiting for you');
  const running = work.filter((step) => ACTIVE_STATES.has(step.state));
  if (running.length === 1) parts.push(`now on step ${running[0].number}`);
  if (running.length > 1) parts.push(`${running.length} running`);
  if (live && work.every((step) => step.state === 'done')) {
    parts.push('writing the answer');
  }
  return parts.join(', ');
}

/** Everything the details block shows, derived from the turn's detail stream. */
export function buildTurnDetails(
  details: readonly SeizuChatDetail[],
  live: boolean,
): TurnDetails {
  const nodes = toNodes(details);
  const planned = plannedSteps(nodes);
  const numbers = stepNumbers(planned);
  // Titles stand in for ids on entries persisted before steps had them.
  const own = (kind: 'step' | 'verify', step: PlanStepData) =>
    nodes.findLast(
      ({ detail }) =>
        detail.kind === kind &&
        (detail.step_id
          ? detail.step_id === step.id
          : detail.title.replace(/^(Step|Verify): /, '') === step.goal),
    )?.detail;
  const owned = (id: string, wanted: (node: DetailNode) => boolean) =>
    nodes.filter((node) => node.detail.step_id === id && wanted(node));
  const isCall = ({ detail }: DetailNode) => CALL_KINDS.has(detail.kind);
  const isThought = ({ detail }: DetailNode) => detail.kind === 'thinking';

  const steps = planned.map((step): TurnStep => {
    const entry = own('step', step);
    const verify = own('verify', step);
    const calls = owned(step.id, isCall);
    const latest = calls.at(-1);
    const state = stepState(step, entry, verify, live);
    const stale = verify?.status === 'superseded' && state !== 'retrying';
    return {
      id: step.id,
      number: numbers.get(step.id) ?? '',
      nested: (numbers.get(step.id) ?? '').includes('.'),
      goal: step.goal,
      state,
      after: step.depends_on.flatMap((dep) => numbers.get(dep) ?? []),
      result: entry?.body || undefined,
      check:
        verify && !stale
          ? {
              passed: verify.status === 'completed',
              reason: verify.body || undefined,
            }
          : undefined,
      parts: planned.filter((other) => other.parent_id === step.id).length,
      calls: calls.length,
      latestCall: latest && callName(latest.detail.title).name,
      thoughts: owned(step.id, isThought).length,
    };
  });

  const calls = groupBySteps(nodes, steps, (kind) => CALL_KINDS.has(kind));
  const thoughts = groupBySteps(nodes, steps, (kind) => kind === 'thinking');
  const callCount = countNodes(calls);
  const thoughtCount = countNodes(thoughts);

  const planBody = nodes.findLast(({ detail }) => detail.kind === 'plan')
    ?.detail.body;
  const mark = planBody?.indexOf(DIAGNOSTICS_MARK) ?? -1;
  const diagnostics =
    planBody && mark >= 0
      ? planBody.slice(mark + DIAGNOSTICS_MARK.length)
      : undefined;

  const common = {
    steps,
    diagnostics,
    calls,
    callCount,
    thoughts,
    thoughtCount,
  };
  if (steps.length > 0) {
    return { ...common, direct: null, summary: planSummary(steps, live) };
  }

  const routing = nodes.findLast(
    ({ detail }) => detail.kind === 'routing',
  )?.detail;
  const planning = routing?.route === 'orchestrate';
  const awaiting = nodes.some(
    (node) => isCall(node) && node.detail.status === 'awaiting',
  );
  const state: StepState = live ? 'running' : awaiting ? 'awaiting' : 'done';
  const latest = nodes.findLast(isCall);
  const tally = callCount > 0 ? `, ${plural(callCount, 'tool call')}` : '';
  const direct = {
    title: planning ? 'Write a plan' : 'Answer directly',
    state: planning && !live ? ('stopped' as const) : state,
    reason: routing?.body || undefined,
    calls: callCount,
    latestCall: latest && callName(latest.detail.title).name,
    thoughts: thoughtCount,
  };
  const phase = planning
    ? live
      ? 'Planning'
      : 'Stopped before planning'
    : live
      ? 'Working'
      : awaiting
        ? 'Waiting for you'
        : 'Answered directly';
  return { ...common, direct, summary: `${phase}${tally}` };
}
