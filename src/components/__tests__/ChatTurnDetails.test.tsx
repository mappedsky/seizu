import {
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from '@testing-library/react';
import { ThemeProvider, createTheme } from '@mui/material/styles';
import ChatTurnDetails from 'src/components/ChatTurnDetails';
import {
  type SeizuChatDetail,
  activeStep,
  buildTurnDetails,
} from 'src/utils/chatDetails';

const plan = (
  ...steps: [
    id: string,
    after?: string[],
    extra?: { status?: string; parent_id?: string },
  ][]
): SeizuChatDetail => ({
  kind: 'plan',
  title: 'Plan',
  status: 'completed',
  steps: steps.map(([id, depends_on = [], extra = {}]) => ({
    id,
    goal: `goal ${id}`,
    depends_on,
    ...extra,
  })),
});
const step = (id: string, status: string, body = ''): SeizuChatDetail => ({
  kind: 'step',
  title: `Step: goal ${id}`,
  status,
  step_id: id,
  body,
});
const verify = (id: string, status: string, body = ''): SeizuChatDetail => ({
  kind: 'verify',
  title: `Verify: goal ${id}`,
  status,
  step_id: id,
  body,
});
const tool = (id: string, step_id?: string): SeizuChatDetail => ({
  kind: 'tool',
  title: `Tool: ${id}`,
  status: 'completed',
  detail_id: id,
  step_id,
});
const thought = (body: string, step_id?: string): SeizuChatDetail => ({
  kind: 'thinking',
  title: 'Thinking',
  status: 'completed',
  detail_id: body,
  step_id,
  body,
});
const states = (details: SeizuChatDetail[], live: boolean) =>
  buildTurnDetails(details, live).steps.map((item) => item.state);

afterEach(cleanup);

describe('buildTurnDetails', () => {
  it('reads each step of a running plan, started or not', () => {
    const details = [
      plan(['a'], ['b'], ['c', ['a', 'b']]),
      step('a', 'completed'),
      verify('a', 'completed'),
      step('b', 'running'),
    ];
    const turn = buildTurnDetails(details, true);
    expect(turn.steps.map((item) => item.state)).toEqual([
      'done',
      'running',
      'waiting',
    ]);
    expect(turn.steps[2].after).toEqual(['1', '2']);
    expect(activeStep(turn)?.id).toBe('b');
    expect(turn.summary).toBe('1 of 3 steps done, now on step 2');
  });

  it('leaves nothing running or waiting once the turn has ended', () => {
    expect(states([plan(['a'], ['b']), step('a', 'running')], false)).toEqual([
      'stopped',
      'stopped',
    ]);
  });

  it('separates a result being checked, rejected and tried again', () => {
    expect(states([plan(['a']), step('a', 'completed')], true)).toEqual([
      'checking',
    ]);
    const rejected = verify('a', 'blocked');
    expect(
      states([plan(['a']), step('a', 'completed'), rejected], true),
    ).toEqual(['failed']);
    expect(states([plan(['a']), step('a', 'running'), rejected], true)).toEqual(
      ['retrying'],
    );
  });

  it('counts the parts of a split step, and not the step itself', () => {
    const turn = buildTurnDetails(
      [
        plan(
          ['a', [], { status: 'expanded' }],
          ['a-x', [], { parent_id: 'a' }],
          ['a-y', [], { parent_id: 'a' }],
          ['b', ['a'], { status: 'skipped' }],
        ),
        step('a-x', 'completed'),
        step('a-y', 'completed'),
      ],
      false,
    );
    expect(turn.steps.map((item) => item.number)).toEqual([
      '1',
      '1.1',
      '1.2',
      '2',
    ]);
    expect(turn.steps[0].parts).toBe(2);
    expect(turn.summary).toBe('2 of 3 steps done, 1 skipped');
  });

  it("files the turn's own thinking around the plan's steps", () => {
    const turn = buildTurnDetails(
      [
        thought('planning'),
        plan(['a']),
        step('a', 'completed'),
        thought('answering'),
        thought('working', 'a'),
      ],
      false,
    );
    expect(
      turn.thoughts.map((group) => [
        group.key,
        group.nodes.map((node) => node.detail.body),
      ]),
    ).toEqual([
      ['before', ['planning']],
      ['step:a', ['working']],
      ['after', ['answering']],
    ]);
  });

  it('keeps plan diagnostics apart from the plan', () => {
    const detail = {
      ...plan(['a']),
      body: '1. goal a\n\nPlan diagnostics: too many steps',
    };
    expect(buildTurnDetails([detail], false).diagnostics).toBe(
      'too many steps',
    );
  });
});

describe('ChatTurnDetails', () => {
  const show = (details: SeizuChatDetail[], isStreaming = false) =>
    render(
      <ThemeProvider theme={createTheme()}>
        <ChatTurnDetails details={details} isStreaming={isStreaming} />
      </ThemeProvider>,
    );

  it("opens a step's tool calls from the plan, and moves focus with it", () => {
    show([
      plan(['a'], ['b']),
      step('a', 'completed'),
      step('b', 'completed'),
      tool('graph__schema', 'a'),
      tool('graph__query', 'b'),
      tool('reports__search', 'b'),
    ]);
    fireEvent.click(screen.getByRole('button', { name: '2 tool calls' }));

    expect(screen.getByRole('tab', { name: 'Tool calls 3' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(document.activeElement).toHaveTextContent('2. goal b');
    const section = document.activeElement!.closest('section')!;
    expect(within(section).getByText('graph__query')).toBeInTheDocument();
    expect(within(section).queryByText('graph__schema')).toBeNull();
  });

  it('says why a step failed without being opened', () => {
    show([
      plan(['a']),
      step('a', 'completed', 'two of three'),
      verify('a', 'blocked', 'One image is missing.'),
    ]);
    expect(screen.getByText('One image is missing.')).toBeInTheDocument();
    expect(screen.queryByText('two of three')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /goal a/ }));
    expect(screen.getByText('Check failed')).toBeInTheDocument();
    expect(screen.getByText('two of three')).toBeInTheDocument();
  });

  it('shows a turn without a plan as one step', () => {
    show(
      [
        {
          kind: 'routing',
          title: 'Routing',
          status: 'completed',
          route: 'simple',
        },
        tool('graph__query'),
      ],
      true,
    );
    expect(
      screen.getByRole('button', { name: 'Details Working, 1 tool call' }),
    ).toBeInTheDocument();
    const row = screen.getByRole('listitem');
    expect(within(row).getByText('Answer directly')).toBeInTheDocument();
    expect(within(row).getByText('graph__query')).toBeInTheDocument();
  });

  it('explains an empty Thinking tab', () => {
    show([plan(['a']), step('a', 'completed')]);
    fireEvent.click(screen.getByRole('tab', { name: 'Thinking' }));
    expect(screen.getByRole('tabpanel')).toHaveTextContent(
      'shown only while the turn runs',
    );
  });
});
