import {
  type ReactNode,
  type SyntheticEvent,
  memo,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import {
  Accordion,
  AccordionDetails,
  AccordionSummary,
  Box,
  ButtonBase,
  Tab,
  Tabs,
  Tooltip,
  Typography,
} from '@mui/material';
import { alpha } from '@mui/material/styles';
import CallSplit from '@mui/icons-material/CallSplit';
import CheckCircle from '@mui/icons-material/CheckCircle';
import ErrorOutlined from '@mui/icons-material/ErrorOutlined';
import ExpandMore from '@mui/icons-material/ExpandMore';
import HourglassEmpty from '@mui/icons-material/HourglassEmpty';
import RadioButtonUnchecked from '@mui/icons-material/RadioButtonUnchecked';
import RemoveCircleOutlined from '@mui/icons-material/RemoveCircleOutlined';
import ConstellationSpinner from 'src/components/ConstellationSpinner';
import { fontFamilyMono } from 'src/theme/typography';
import {
  type DetailGroup,
  type DetailNode,
  type SeizuChatDetail,
  type StepState,
  type TurnDetails,
  type TurnStep,
  activeStep,
  buildTurnDetails,
  callName,
  detailsEqual,
  plural,
} from 'src/utils/chatDetails';

type DetailTab = 'plan' | 'calls' | 'thinking';
type OpenStep = (tab: DetailTab, stepId?: string) => void;

const NODE_SIZE = 18;
// Two lines of the panel at its full width. A longer goal is cut there until
// its row is opened, so a wordy plan still shows its later steps.
const LONG_TITLE = 120;

const STATE_LABEL: Record<StepState, string> = {
  waiting: 'Not started',
  running: 'Running',
  retrying: 'Trying again',
  checking: 'Checking the result',
  unchecked: 'Not checked yet',
  awaiting: 'Waiting for you',
  done: 'Done',
  failed: 'Failed',
  skipped: 'Skipped',
  stopped: 'Not finished',
  split: 'Split into parts',
};

function StateIcon({ state, size }: { state: StepState; size: number }) {
  const sx = { display: 'block', fontSize: size };
  let icon: ReactNode;
  switch (state) {
    case 'running':
    case 'retrying':
    case 'checking':
      icon = <ConstellationSpinner size={size} />;
      break;
    case 'done':
      icon = <CheckCircle sx={{ ...sx, color: 'success.main' }} />;
      break;
    case 'failed':
      icon = <ErrorOutlined sx={{ ...sx, color: 'error.main' }} />;
      break;
    case 'unchecked':
      icon = <HourglassEmpty sx={{ ...sx, color: 'text.secondary' }} />;
      break;
    case 'awaiting':
      icon = <HourglassEmpty sx={{ ...sx, color: 'warning.main' }} />;
      break;
    case 'split':
      icon = (
        <CallSplit
          sx={{ ...sx, color: 'text.secondary', transform: 'rotate(180deg)' }}
        />
      );
      break;
    case 'waiting':
      icon = <RadioButtonUnchecked sx={{ ...sx, color: 'text.secondary' }} />;
      break;
    default:
      icon = <RemoveCircleOutlined sx={{ ...sx, color: 'text.secondary' }} />;
  }
  return (
    <Tooltip title={STATE_LABEL[state]}>
      <Box
        component="span"
        role="img"
        aria-label={STATE_LABEL[state]}
        sx={{ display: 'inline-flex', flexShrink: 0 }}
      >
        {icon}
      </Box>
    </Tooltip>
  );
}

/** A call's own status, in the vocabulary the plan uses. */
function callState(status: string | undefined, live: boolean): StepState {
  switch (status) {
    case 'running':
      return live ? 'running' : 'stopped';
    case 'awaiting':
    case 'pending':
      return 'awaiting';
    case 'blocked':
    case 'failed':
    case 'denied':
      return 'failed';
    default:
      return 'done';
  }
}

function DetailText({
  label,
  value,
  prose = false,
}: {
  label?: string;
  value: string;
  prose?: boolean;
}) {
  return (
    <Box sx={{ mt: 0.75 }}>
      {label ? (
        <Typography color="text.secondary" variant="caption">
          {label}
        </Typography>
      ) : null}
      <Box
        component="pre"
        sx={(theme) => ({
          // The same light Starlight tint as code in an answer.
          bgcolor: alpha(
            theme.palette.primary.main,
            theme.palette.mode === 'dark' ? 0.08 : 0.05,
          ),
          borderRadius: 1,
          fontFamily: prose ? 'inherit' : fontFamilyMono,
          fontSize: prose ? '0.8125rem' : '0.75rem',
          lineHeight: prose ? 1.6 : 1.55,
          m: 0,
          mt: label ? 0.25 : 0,
          overflowX: 'auto',
          px: 1,
          py: 0.75,
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
        })}
      >
        {value}
      </Box>
    </Box>
  );
}

const clampLines = {
  display: '-webkit-box',
  overflow: 'hidden',
  WebkitBoxOrient: 'vertical',
  WebkitLineClamp: 2,
} as const;

const focusRing = {
  '&.Mui-focusVisible': {
    outline: '2px solid',
    outlineColor: 'primary.main',
    outlineOffset: -2,
  },
} as const;

function EvidenceLink({
  children,
  onClick,
}: {
  children: ReactNode;
  onClick: () => void;
}) {
  return (
    <ButtonBase
      onClick={onClick}
      sx={{
        ...focusRing,
        borderRadius: 0.5,
        color: 'primary.main',
        font: 'inherit',
        verticalAlign: 'baseline',
        // Reaches the 24px pointer target without spreading the line apart.
        my: -0.5,
        py: 0.5,
        '&:hover': { textDecoration: 'underline' },
      }}
    >
      {children}
    </ButtonBase>
  );
}

/** One stop on the plan's track. */
function TrackRow({
  id,
  number,
  nested = false,
  title,
  state,
  last,
  notes,
  problem,
  calls,
  latestCall,
  thoughts,
  onOpen,
  children,
}: {
  id?: string;
  number?: string;
  nested?: boolean;
  title: string;
  state: StepState;
  last: boolean;
  notes: string[];
  problem?: string;
  calls: number;
  latestCall?: string;
  thoughts: number;
  onOpen: OpenStep;
  children?: ReactNode;
}) {
  const [expanded, setExpanded] = useState(false);
  const bodyId = useId();
  const expandable = Boolean(children) || title.length > LONG_TITLE;
  const active =
    state === 'running' || state === 'retrying' || state === 'checking';
  const idle = state === 'waiting' || state === 'skipped';
  const facts: { key: string; node: ReactNode }[] = notes.map((note) => ({
    key: note,
    node: note,
  }));
  if (calls > 0) {
    facts.push({
      key: 'calls',
      node: (
        <EvidenceLink onClick={() => onOpen('calls', id)}>
          {plural(calls, 'tool call')}
        </EvidenceLink>
      ),
    });
  }
  if (thoughts > 0) {
    facts.push({
      key: 'thinking',
      node: (
        <EvidenceLink onClick={() => onOpen('thinking', id)}>
          Thinking
        </EvidenceLink>
      ),
    });
  }
  if (active && latestCall) {
    facts.push({
      key: 'latest',
      node: (
        <Box component="span" sx={{ wordBreak: 'break-word' }}>
          latest{' '}
          <Box component="code" sx={{ fontFamily: fontFamilyMono }}>
            {latestCall}
          </Box>
        </Box>
      ),
    });
  }
  const titleText = (
    <Typography
      component="span"
      sx={{
        color: idle ? 'text.secondary' : 'text.primary',
        flex: 1,
        fontSize: '0.8125rem',
        fontWeight: active ? 600 : 500,
        lineHeight: 1.45,
        minWidth: 0,
        textAlign: 'left',
        wordBreak: 'break-word',
        ...(expandable && !expanded ? clampLines : {}),
      }}
    >
      {number ? (
        <Box
          component="span"
          sx={{ fontVariantNumeric: 'tabular-nums', mr: 0.75 }}
        >
          {number}.
        </Box>
      ) : null}
      {title}
    </Typography>
  );
  return (
    <Box
      component="li"
      aria-current={active ? 'step' : undefined}
      data-step={id}
      sx={{ display: 'flex', gap: 1, pl: nested ? 3 : 0 }}
    >
      <Box
        sx={{
          alignItems: 'center',
          display: 'flex',
          flexDirection: 'column',
          flexShrink: 0,
          pt: 0.625,
          width: NODE_SIZE,
        }}
      >
        <StateIcon state={state} size={NODE_SIZE} />
        {last ? null : (
          <Box
            sx={{
              bgcolor: state === 'done' ? 'primary.main' : 'divider',
              flex: 1,
              mb: -0.25,
              minHeight: 8,
              mt: 0.375,
              transition: 'background-color 200ms ease-out',
              width: '2px',
              '@media (prefers-reduced-motion: reduce)': { transition: 'none' },
            }}
          />
        )}
      </Box>
      <Box sx={{ flex: 1, minWidth: 0, pb: last ? 0.5 : 1 }}>
        {expandable ? (
          <ButtonBase
            aria-controls={children && expanded ? bodyId : undefined}
            aria-expanded={expanded}
            onClick={() => setExpanded((open) => !open)}
            sx={{
              ...focusRing,
              alignItems: 'flex-start',
              borderRadius: 0.5,
              gap: 0.5,
              mx: -0.5,
              px: 0.5,
              py: 0.5,
              width: 'calc(100% + 8px)',
              '&:hover': { bgcolor: 'action.hover' },
            }}
          >
            {titleText}
            <ExpandMore
              sx={{
                color: 'text.secondary',
                fontSize: 18,
                transform: expanded ? 'rotate(180deg)' : 'none',
              }}
            />
          </ButtonBase>
        ) : (
          <Box sx={{ display: 'flex', py: 0.5 }}>{titleText}</Box>
        )}
        {facts.length > 0 ? (
          <Typography
            component="div"
            variant="caption"
            sx={{
              color: 'text.secondary',
              display: 'flex',
              flexWrap: 'wrap',
              alignItems: 'baseline',
              columnGap: 1.5,
              rowGap: 0.25,
            }}
          >
            {facts.map((fact) => (
              <span key={fact.key}>{fact.node}</span>
            ))}
          </Typography>
        ) : null}
        {problem && !expanded ? (
          <Typography
            variant="caption"
            sx={{
              color: 'text.primary',
              ...clampLines,
              mt: 0.25,
              wordBreak: 'break-word',
            }}
          >
            {problem}
          </Typography>
        ) : null}
        {children && expanded ? <Box id={bodyId}>{children}</Box> : null}
      </Box>
    </Box>
  );
}

function stepNotes(step: TurnStep): string[] {
  const notes: string[] = [];
  // A finished step's mark says enough, so the line is left to its evidence.
  if (step.state === 'split') {
    notes.push(`Split into ${plural(step.parts, 'part')}`);
  } else if (step.state !== 'done') {
    notes.push(STATE_LABEL[step.state]);
  }
  if (step.state === 'waiting' && step.after.length > 0) {
    notes.push(
      `After ${step.after.length === 1 ? 'step' : 'steps'} ${step.after.join(', ')}`,
    );
  }
  return notes;
}

function PlanTab({ turn, onOpen }: { turn: TurnDetails; onOpen: OpenStep }) {
  const { direct, steps } = turn;
  return (
    <Box component="ol" sx={{ listStyle: 'none', m: 0, p: 0 }}>
      {direct ? (
        <TrackRow
          title={direct.title}
          state={direct.state}
          last
          notes={direct.state === 'done' ? [] : [STATE_LABEL[direct.state]]}
          calls={direct.calls}
          latestCall={direct.latestCall}
          thoughts={direct.thoughts}
          onOpen={onOpen}
        >
          {direct.reason ? (
            <DetailText prose label="Why" value={direct.reason} />
          ) : null}
        </TrackRow>
      ) : null}
      {steps.map((step, index) => {
        const failedCheck = step.check && !step.check.passed;
        const unfinished = step.state === 'failed' || step.state === 'retrying';
        return (
          <TrackRow
            key={step.id}
            id={step.id}
            number={step.number}
            nested={step.nested}
            title={step.goal}
            state={step.state}
            last={index === steps.length - 1}
            notes={stepNotes(step)}
            problem={
              unfinished
                ? failedCheck
                  ? (step.check?.reason ?? step.result)
                  : step.result
                : undefined
            }
            calls={step.calls}
            latestCall={step.latestCall}
            thoughts={step.thoughts}
            onOpen={onOpen}
          >
            {step.result || step.check?.reason ? (
              <>
                {step.check?.reason ? (
                  <DetailText
                    prose
                    label={step.check.passed ? 'Check passed' : 'Check failed'}
                    value={step.check.reason}
                  />
                ) : null}
                {step.result ? (
                  <DetailText prose label="Result" value={step.result} />
                ) : null}
              </>
            ) : null}
          </TrackRow>
        );
      })}
      {turn.diagnostics ? (
        <Typography
          component="li"
          variant="caption"
          sx={{ color: 'text.secondary', display: 'block', mt: 0.5 }}
        >
          Planning problem: {turn.diagnostics}
        </Typography>
      ) : null}
    </Box>
  );
}

/** Entries under the plan step that owns them, whose heading stays in view. */
function StepGroups({
  groups,
  hasPlan,
  renderNode,
}: {
  groups: DetailGroup[];
  hasPlan: boolean;
  renderNode: (node: DetailNode) => ReactNode;
}) {
  return groups.map((group) => (
    <Box
      component="section"
      key={group.key}
      data-step={group.step?.id}
      sx={{ '& + &': { mt: 1.5 } }}
    >
      {hasPlan ? (
        <Box
          data-step-heading
          tabIndex={-1}
          sx={{
            bgcolor: 'background.default',
            outline: 'none',
            position: 'sticky',
            py: 0.5,
            // The panel's own padding, so nothing shows above the heading.
            top: -8,
            zIndex: 1,
          }}
        >
          <Typography
            noWrap
            title={group.step?.goal}
            variant="caption"
            sx={{ display: 'block', fontWeight: 600 }}
          >
            {group.step
              ? `${group.step.number}. ${group.step.goal}`
              : group.key === 'before'
                ? 'Before the plan'
                : 'After the plan'}
          </Typography>
        </Box>
      ) : null}
      {group.nodes.map((node, index) => (
        <Box key={node.detail.detail_id ?? `${node.detail.title}-${index}`}>
          {renderNode(node)}
        </Box>
      ))}
    </Box>
  ));
}

function CallRow({ node, live }: { node: DetailNode; live: boolean }) {
  const { detail } = node;
  const [expanded, setExpanded] = useState(false);
  const bodyId = useId();
  const hasContent = Boolean(detail.arguments || detail.body);
  const { kind, name } = callName(detail.title);
  const label = (
    <>
      <StateIcon state={callState(detail.status, live)} size={14} />
      <Typography
        component="span"
        variant="caption"
        sx={{
          flex: 1,
          minWidth: 0,
          textAlign: 'left',
          wordBreak: 'break-word',
        }}
      >
        {kind === 'Skill' ? 'Skill ' : null}
        <Box component="span" sx={{ fontFamily: fontFamilyMono }}>
          {name}
        </Box>
      </Typography>
    </>
  );
  const row = { alignItems: 'center', gap: 1, minHeight: 28, width: '100%' };
  return (
    <Box>
      {hasContent ? (
        <ButtonBase
          aria-controls={expanded ? bodyId : undefined}
          aria-expanded={expanded}
          onClick={() => setExpanded((open) => !open)}
          sx={{
            ...focusRing,
            ...row,
            borderRadius: 0.5,
            '&:hover': { bgcolor: 'action.hover' },
          }}
        >
          {label}
          <ExpandMore
            sx={{
              color: 'text.secondary',
              fontSize: 18,
              transform: expanded ? 'rotate(180deg)' : 'none',
            }}
          />
        </ButtonBase>
      ) : (
        <Box sx={{ ...row, display: 'flex' }}>{label}</Box>
      )}
      {expanded ? (
        <Box id={bodyId} sx={{ pb: 1, pl: 2.75 }}>
          {detail.arguments ? (
            <DetailText label="Arguments" value={detail.arguments} />
          ) : null}
          {detail.body ? (
            <DetailText label="Output" value={detail.body} />
          ) : null}
        </Box>
      ) : null}
      {node.children.length > 0 ? (
        <Box sx={{ pl: 2.75 }}>
          {node.children.map((child, index) => (
            <CallRow
              key={child.detail.detail_id ?? `${child.detail.title}-${index}`}
              node={child}
              live={live}
            />
          ))}
        </Box>
      ) : null}
    </Box>
  );
}

function Thought({ detail, live }: { detail: SeizuChatDetail; live: boolean }) {
  const about = detail.title.replace(/^Thinking(: )?/, '');
  const running = live && detail.status === 'running';
  return (
    <Box sx={{ maxWidth: '70ch', py: 0.75 }}>
      {about || running ? (
        <Typography
          component="div"
          variant="caption"
          sx={{
            alignItems: 'center',
            color: 'text.secondary',
            display: 'flex',
            gap: 0.75,
          }}
        >
          {about
            ? about.charAt(0).toUpperCase() + about.slice(1)
            : 'Still thinking'}
          {running ? <StateIcon state="running" size={14} /> : null}
        </Typography>
      ) : null}
      <Typography
        sx={{
          fontSize: '0.8125rem',
          lineHeight: 1.6,
          whiteSpace: 'pre-wrap',
          wordBreak: 'break-word',
        }}
      >
        {detail.body}
      </Typography>
    </Box>
  );
}

function EmptyTab({ children }: { children: ReactNode }) {
  return (
    <Typography color="text.secondary" sx={{ py: 0.5 }} variant="body2">
      {children}
    </Typography>
  );
}

function TabLabel({ children, count }: { children: string; count: number }) {
  return (
    <span>
      {/* The space keeps the count out of the word in the tab's name. */}
      {children}{' '}
      {count > 0 ? (
        <Box
          component="span"
          sx={{
            color: 'text.secondary',
            fontVariantNumeric: 'tabular-nums',
            fontWeight: 400,
            ml: 0.5,
          }}
        >
          {count}
        </Box>
      ) : null}
    </span>
  );
}

/** Whether a row's first line shows. The row itself can outgrow the panel. */
function headingInView(row: HTMLElement, panel: HTMLElement): boolean {
  const view = panel.getBoundingClientRect();
  const top = row.getBoundingClientRect().top;
  return top >= view.top && top <= view.bottom - 32;
}

/** How a turn was answered, at the top of it: its plan, calls and thinking.
 *
 * Open by default, on the plan, and in normal flow. Only a click opens, closes
 * or changes tab, whatever arrives while the turn runs (AGT-044, AGT-066).
 */
const ChatTurnDetails = memo(
  function ChatTurnDetails({
    details,
    isStreaming = false,
  }: {
    details: SeizuChatDetail[];
    isStreaming?: boolean;
  }) {
    const baseId = useId();
    const panelRef = useRef<HTMLDivElement | null>(null);
    // Whether new content may move the panel: true until the reader scrolls
    // away from it, and again once they return.
    const followRef = useRef(true);
    const targetRef = useRef<string | null>(null);
    const [expanded, setExpanded] = useState(true);
    const [tab, setTab] = useState<DetailTab>('plan');
    const turn = useMemo(
      () => buildTurnDetails(details, isStreaming),
      [details, isStreaming],
    );
    const activeId = activeStep(turn)?.id;

    const rowFor = (stepId: string): HTMLElement | undefined =>
      Array.from(
        panelRef.current?.querySelectorAll<HTMLElement>('[data-step]') ?? [],
      ).find((row) => row.dataset.step === stepId);

    const onOpen: OpenStep = (next, stepId) => {
      targetRef.current = stepId ?? '';
      followRef.current = !stepId;
      setTab(next);
    };

    // A step's link lands on that step's entries, and takes focus with it: the
    // link itself is gone with the plan.
    useLayoutEffect(() => {
      const target = targetRef.current;
      const panel = panelRef.current;
      if (target === null || !panel) return;
      targetRef.current = null;
      const row = target ? rowFor(target) : undefined;
      if (row) {
        panel.scrollTop +=
          row.getBoundingClientRect().top -
          panel.getBoundingClientRect().top -
          8;
      }
      (row?.querySelector<HTMLElement>('[data-step-heading]') ?? panel).focus({
        preventScroll: true,
      });
    }, [tab]);

    // Follow output from the position recorded before it grew. The plan follows
    // the step being worked on; the other tabs follow their end.
    useLayoutEffect(() => {
      const panel = panelRef.current;
      if (!panel || !expanded || !isStreaming || !followRef.current) return;
      if (tab !== 'plan') {
        panel.scrollTop = panel.scrollHeight;
        return;
      }
      const row = activeId ? rowFor(activeId) : undefined;
      if (!row) return;
      if (!headingInView(row, panel)) {
        panel.scrollTop +=
          row.getBoundingClientRect().top -
          panel.getBoundingClientRect().top -
          8;
      }
    }, [turn, activeId, tab, expanded, isStreaming]);

    const onScroll = () => {
      const panel = panelRef.current;
      if (!panel || panel.clientHeight === 0) return;
      if (tab !== 'plan') {
        followRef.current =
          panel.scrollHeight - panel.scrollTop - panel.clientHeight < 80;
        return;
      }
      const row = activeId ? rowFor(activeId) : undefined;
      if (!row) return;
      followRef.current = headingInView(row, panel);
    };

    if (details.length === 0) return null;
    const hasPlan = turn.steps.length > 0;
    return (
      <Accordion
        disableGutters
        elevation={0}
        square
        expanded={expanded}
        onChange={(_event, nextExpanded) => setExpanded(nextExpanded)}
        slotProps={{ transition: { timeout: 0 } }}
        sx={{
          bgcolor: 'transparent',
          border: 1,
          borderColor: 'divider',
          borderRadius: 1,
          boxSizing: 'border-box',
          mb: 1.5,
          width: '100%',
          '&:before': { display: 'none' },
        }}
      >
        <AccordionSummary
          expandIcon={<ExpandMore fontSize="small" />}
          sx={{
            minHeight: 36,
            px: 1.5,
            py: 0,
            '& .MuiAccordionSummary-content': {
              alignItems: 'baseline',
              gap: 1,
              minWidth: 0,
              my: 0.5,
            },
          }}
        >
          <Typography sx={{ fontWeight: 600 }} variant="caption">
            Details
          </Typography>
          <Typography
            color="text.secondary"
            sx={{ fontVariantNumeric: 'tabular-nums', minWidth: 0 }}
            variant="caption"
          >
            {turn.summary}
          </Typography>
        </AccordionSummary>
        <AccordionDetails sx={{ p: 0 }}>
          <Tabs
            aria-label="Turn details"
            value={tab}
            onChange={(_event: SyntheticEvent, next: DetailTab) => {
              followRef.current = true;
              setTab(next);
            }}
            sx={{
              borderBottom: 1,
              borderColor: 'divider',
              minHeight: 36,
              px: 0.5,
              '& .MuiTab-root': {
                fontSize: '0.8125rem',
                fontWeight: 500,
                minHeight: 36,
                minWidth: 0,
                px: 1,
                py: 0,
                textTransform: 'none',
                '@media (pointer: coarse)': { minHeight: 44 },
              },
            }}
          >
            {(
              [
                ['plan', 'Plan', 0],
                ['calls', 'Tool calls', turn.callCount],
                ['thinking', 'Thinking', turn.thoughtCount],
              ] as const
            ).map(([value, label, count]) => (
              <Tab
                key={value}
                value={value}
                id={`${baseId}-${value}`}
                aria-controls={`${baseId}-panel`}
                label={<TabLabel count={count}>{label}</TabLabel>}
              />
            ))}
          </Tabs>
          <Box
            // One panel per tab, so each opens at its own scroll position.
            key={tab}
            ref={panelRef}
            id={`${baseId}-panel`}
            role="tabpanel"
            aria-labelledby={`${baseId}-${tab}`}
            tabIndex={0}
            onScroll={onScroll}
            sx={{
              // A bound, not a reservation: a short plan takes only its rows.
              maxHeight: 'min(320px, 40vh)',
              overflowY: 'auto',
              px: 1.5,
              py: 1,
              '&:focus-visible': {
                outline: '2px solid',
                outlineColor: 'primary.main',
                outlineOffset: -2,
              },
            }}
          >
            {tab === 'plan' ? <PlanTab turn={turn} onOpen={onOpen} /> : null}
            {tab === 'calls' ? (
              turn.callCount > 0 ? (
                <StepGroups
                  groups={turn.calls}
                  hasPlan={hasPlan}
                  renderNode={(node) => (
                    <CallRow node={node} live={isStreaming} />
                  )}
                />
              ) : (
                <EmptyTab>
                  {isStreaming
                    ? 'No tools called yet.'
                    : 'This turn called no tools.'}
                </EmptyTab>
              )
            ) : null}
            {tab === 'thinking' ? (
              turn.thoughtCount > 0 ? (
                <StepGroups
                  groups={turn.thoughts}
                  hasPlan={hasPlan}
                  renderNode={(node) => (
                    <Thought detail={node.detail} live={isStreaming} />
                  )}
                />
              ) : (
                <EmptyTab>
                  {isStreaming
                    ? 'No thinking yet. Some models don’t share theirs.'
                    : hasPlan
                      ? 'No thinking was saved. A plan step’s thinking is shown only while the turn runs.'
                      : 'No thinking was saved for this turn.'}
                </EmptyTab>
              )
            ) : null}
          </Box>
        </AccordionDetails>
      </Accordion>
    );
  },
  (previous, next) =>
    previous.isStreaming === next.isStreaming &&
    detailsEqual(previous.details, next.details),
);

export default ChatTurnDetails;
