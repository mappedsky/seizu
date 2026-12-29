import { useEffect, useImperativeHandle, useRef, useState } from 'react';
import {
  Box,
  Button,
  CircularProgress,
  IconButton,
  InputBase,
  LinearProgress,
  Tooltip,
  Typography,
} from '@mui/material';
import AutoAwesome from '@mui/icons-material/AutoAwesome';
import PlayArrow from '@mui/icons-material/PlayArrow';
import Close from '@mui/icons-material/Close';
import ModelProfileSelect from 'src/components/ModelProfileSelect';
import type {
  ReasoningEffort,
  ModelProfileChoice,
} from 'src/hooks/useModelProfilesApi';
import { fontFamilyMono, fontFamilySans } from 'src/theme/typography';

/**
 * The question the query in the editor came from. A note tied to a history
 * entry is shown only while that entry is the one running, so a later run
 * hides it without anything having to clear it.
 */
export interface QueryProvenance {
  historyId: string | null;
  prompt: string;
  explanation?: string;
  problems?: string[];
  /** `warning` for a query that did not validate, and so was not run. */
  severity: 'info' | 'warning';
  /** What generated it, e.g. "Accurate · low"; absent for a restored entry. */
  answeredBy?: string;
}

/** Why a question produced no query. */
export interface AskFailure {
  problems: string[];
  explanation?: string;
}

export interface ModelPick {
  profiles: ModelProfileChoice[];
  profileId: string;
  reasoningEffort: ReasoningEffort | '';
  onChange: (profileId: string, reasoningEffort: ReasoningEffort) => void;
}

// The editor starts at one line and grows with the query up to this many
// lines, then scrolls, so the graph keeps most of the page.
const QUERY_MAX_ROWS = 12;
const QUESTION_MAX_ROWS = 4;

// The modifier this platform's users reach for; either one runs the query.
export const RUN_SHORTCUT =
  typeof navigator !== 'undefined' && /Mac|iP(hone|ad)/.test(navigator.platform)
    ? '⌘+Enter'
    : 'Ctrl+Enter';

const primaryButtonSx = {
  bgcolor: 'primary.main',
  color: 'primary.contrastText',
  flexShrink: 0,
  height: 32,
  width: 32,
  '&:hover': { bgcolor: 'primary.dark' },
  '&.Mui-disabled': {
    bgcolor: 'action.disabledBackground',
    color: 'action.disabled',
  },
} as const;

const cypherInputSx = {
  fontFamily: fontFamilyMono,
  fontSize: 13,
  // Show the characters as typed: `->` stays two glyphs, not an arrow.
  fontVariantLigatures: 'none',
  lineHeight: 1.6,
  py: 0.5,
} as const;

export interface QueryComposerHandle {
  /** Puts the cursor back in whichever field was last in use. */
  focus: () => void;
}

interface QueryComposerProps {
  /** Whether this user can ask for a query at all. */
  canGenerate: boolean;
  /** Holds back running and asking, while the query is being opened. */
  submitDisabled?: boolean;
  queryText: string;
  onQueryTextChange: (value: string) => void;
  onRun: () => void;
  questionText: string;
  onQuestionTextChange: (value: string) => void;
  onGenerate: () => void;
  onCancelGenerate: () => void;
  /** `performance.now()` when the pending generation started, else null. */
  generatingSince: number | null;
  /** Why the question in the field was not answered. */
  failure: AskFailure | null;
  provenance: QueryProvenance | null;
  modelPick: ModelPick | null;
  ref?: React.Ref<QueryComposerHandle>;
}

/**
 * The console's query box: a question field over the Cypher, and one button.
 * With a question in the field, that is what is sent, and the Cypher is locked
 * as what it will change; otherwise the Cypher is run (UI-007).
 */
export default function QueryComposer(props: QueryComposerProps) {
  if (!props.canGenerate) return <CypherOnlyComposer {...props} />;
  return <AskComposer {...props} />;
}

function CypherOnlyComposer({
  submitDisabled = false,
  queryText,
  onQueryTextChange,
  onRun,
  ref,
}: QueryComposerProps) {
  const cypherRef = useRef<HTMLTextAreaElement | null>(null);
  useImperativeHandle(ref, () => ({
    focus: () => cypherRef.current?.focus(),
  }));
  return (
    <ComposerSurface busy={false}>
      <Box
        sx={{
          alignItems: 'flex-end',
          display: 'flex',
          gap: 1,
          pl: 1.5,
          pr: 0.75,
          py: 0.75,
        }}
      >
        <CypherInput
          value={queryText}
          onChange={onQueryTextChange}
          onSubmit={onRun}
          readOnly={false}
          inputRef={cypherRef}
        />
        <SubmitButton
          disabled={submitDisabled || !queryText.trim()}
          onSubmit={onRun}
        />
      </Box>
    </ComposerSurface>
  );
}

function AskComposer({
  submitDisabled = false,
  queryText,
  onQueryTextChange,
  onRun,
  questionText,
  onQuestionTextChange,
  onGenerate,
  onCancelGenerate,
  generatingSince,
  failure,
  provenance,
  modelPick,
  ref,
}: QueryComposerProps) {
  const generating = generatingSince !== null;
  const hasQuery = queryText.trim() !== '';
  const asking = questionText.trim() !== '';
  const locked = asking || generating;
  const questionRef = useRef<HTMLTextAreaElement | null>(null);
  const cypherRef = useRef<HTMLTextAreaElement | null>(null);
  const lastFieldRef = useRef(questionRef);
  useImperativeHandle(ref, () => ({
    focus: () => lastFieldRef.current.current?.focus(),
  }));

  const submit = () => {
    if (generating) return;
    if (asking) onGenerate();
    else onRun();
  };

  const handleQuestionKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') {
      e.preventDefault();
      if (generating) onCancelGenerate();
      else onQuestionTextChange('');
      return;
    }
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      // An empty field is not a request to run the query below it.
      if (asking) submit();
    }
  };

  return (
    <ComposerSurface busy={generating}>
      <Box sx={{ py: 0.75 }}>
        <Box sx={rowSx}>
          <Box sx={{ ...fieldSx, display: 'flex', gap: 1 }}>
            <AutoAwesome
              aria-hidden
              sx={{
                color: 'primary.main',
                flexShrink: 0,
                fontSize: 16,
                mt: '8px',
              }}
            />
            <InputBase
              multiline
              fullWidth
              minRows={1}
              maxRows={QUESTION_MAX_ROWS}
              value={questionText}
              readOnly={generating}
              inputRef={questionRef}
              onFocus={() => {
                lastFieldRef.current = questionRef;
              }}
              onChange={(e) => onQuestionTextChange(e.target.value)}
              onKeyDown={handleQuestionKeyDown}
              placeholder={
                hasQuery
                  ? 'Ask for a change — only the ones published this year?'
                  : 'Ask about the graph — which S3 buckets are public?'
              }
              inputProps={{ 'aria-label': 'Question' }}
              sx={{
                fontFamily: fontFamilySans,
                fontSize: 14,
                lineHeight: 1.6,
                py: 0.5,
              }}
            />
            {asking && !generating && (
              <Tooltip title="Clear question (Esc)">
                <IconButton
                  aria-label="Clear question"
                  size="small"
                  sx={{ alignSelf: 'flex-start', height: 32, width: 32 }}
                  onClick={() => {
                    onQuestionTextChange('');
                    questionRef.current?.focus();
                  }}
                >
                  <Close fontSize="small" />
                </IconButton>
              </Tooltip>
            )}
          </Box>
          <Box sx={controlsSx}>
            {modelPick && (
              <ModelProfileSelect
                profiles={modelPick.profiles}
                profileId={modelPick.profileId}
                reasoningEffort={modelPick.reasoningEffort}
                disabled={generating}
                onChange={modelPick.onChange}
              />
            )}
          </Box>
        </Box>
        {failure && <Failure failure={failure} />}
      </Box>

      <Box
        sx={{
          bgcolor: 'action.hover',
          borderTop: 1,
          borderColor: 'divider',
          py: 0.75,
        }}
      >
        {provenance && <Origin provenance={provenance} locked={locked} />}
        <Box sx={rowSx}>
          <Box sx={fieldSx}>
            <CypherInput
              value={queryText}
              onChange={onQueryTextChange}
              onSubmit={submit}
              // It can still be read and copied.
              readOnly={locked}
              inputRef={cypherRef}
              onFocus={() => {
                lastFieldRef.current = cypherRef;
              }}
            />
          </Box>
          <Box sx={controlsSx}>
            {generating ? (
              <>
                <Elapsed since={generatingSince} />
                <Button
                  size="small"
                  onClick={onCancelGenerate}
                  sx={{
                    color: 'text.secondary',
                    flexShrink: 0,
                    textTransform: 'none',
                  }}
                >
                  Cancel
                </Button>
                <Box sx={{ ...primaryButtonSx, ...centeredSx }}>
                  <CircularProgress
                    size={16}
                    color="inherit"
                    aria-label="Generating query"
                  />
                </Box>
              </>
            ) : (
              <SubmitButton
                asking={asking}
                disabled={submitDisabled || (!asking && !hasQuery)}
                onSubmit={submit}
              />
            )}
          </Box>
        </Box>
      </Box>
    </ComposerSurface>
  );
}

// A field with its controls at the end of its last line, which drop below it
// when there is no room for both.
const rowSx = {
  alignItems: 'flex-end',
  display: 'flex',
  flexWrap: 'wrap',
  gap: 1,
  pl: 1.5,
  pr: 0.75,
} as const;
const fieldSx = { flex: '1 1 220px', minWidth: 0 } as const;
const controlsSx = {
  alignItems: 'center',
  display: 'flex',
  gap: 1,
  justifyContent: 'flex-end',
  maxWidth: '100%',
  minHeight: 32,
  ml: 'auto',
  minWidth: 0,
} as const;

const centeredSx = {
  alignItems: 'center',
  borderRadius: '50%',
  display: 'flex',
  justifyContent: 'center',
} as const;

function ComposerSurface({
  busy,
  children,
}: {
  busy: boolean;
  children: React.ReactNode;
}) {
  return (
    <Box
      data-testid="query-composer"
      aria-busy={busy}
      sx={{
        bgcolor: 'background.paper',
        border: 1,
        borderColor: busy ? 'primary.main' : 'divider',
        borderRadius: 2,
        flexShrink: 0,
        mt: 1.5,
        overflow: 'hidden',
        position: 'relative',
        transition: 'border-color 120ms ease',
        '&:focus-within': { borderColor: 'primary.main' },
      }}
    >
      {busy && (
        <LinearProgress
          aria-hidden
          sx={{ height: 2, left: 0, position: 'absolute', right: 0, top: 0 }}
        />
      )}
      {children}
    </Box>
  );
}

/** Under the question it is about, which stays in the field to try again. */
function Failure({ failure }: { failure: AskFailure }) {
  return (
    <Box
      role="alert"
      data-testid="ask-failure"
      sx={{ overflowWrap: 'anywhere', pl: 4.5, pr: 1.5, pt: 0.25 }}
    >
      {failure.explanation && (
        <Typography variant="body2" sx={{ color: 'text.secondary' }}>
          {failure.explanation}
        </Typography>
      )}
      {failure.problems.map((problem) => (
        <Typography
          key={problem}
          variant="body2"
          sx={{ color: 'error.main', fontSize: 13 }}
        >
          {problem}
        </Typography>
      ))}
    </Box>
  );
}

/** Where the query below came from: a caption to it, not something to act on. */
function Origin({
  provenance,
  locked,
}: {
  provenance: QueryProvenance;
  /** Quieted along with the query it captions. */
  locked: boolean;
}) {
  const invalid = provenance.severity === 'warning';
  const about = [provenance.explanation, provenance.answeredBy]
    .filter(Boolean)
    .join(' · ');
  return (
    <Box
      role={invalid ? 'alert' : undefined}
      data-testid="query-origin"
      sx={{
        color: 'text.secondary',
        fontSize: 12,
        lineHeight: 1.5,
        overflowWrap: 'anywhere',
        px: 1.5,
        pb: 0.25,
        pt: 0.25,
      }}
    >
      <Box sx={{ color: locked ? undefined : 'text.primary', fontWeight: 500 }}>
        “{provenance.prompt}”
      </Box>
      {about && <Box>{about}</Box>}
      {invalid && (
        <Box sx={{ color: 'warning.main' }}>
          The generated query did not validate, so it was not run. Edit it, or
          ask for a change.
        </Box>
      )}
      {provenance.problems?.map((problem) => (
        <Box key={problem} sx={{ color: invalid ? 'warning.main' : undefined }}>
          {problem}
        </Box>
      ))}
    </Box>
  );
}

function CypherInput({
  value,
  onChange,
  onSubmit,
  readOnly,
  inputRef,
  onFocus,
}: {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  readOnly: boolean;
  inputRef?: React.Ref<HTMLTextAreaElement>;
  onFocus?: () => void;
}) {
  return (
    <InputBase
      multiline
      fullWidth
      minRows={1}
      maxRows={QUERY_MAX_ROWS}
      value={value}
      readOnly={readOnly}
      inputRef={inputRef}
      onFocus={onFocus}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          onSubmit();
        }
      }}
      placeholder={`MATCH (n) RETURN n LIMIT 25 · ${RUN_SHORTCUT} to run`}
      inputProps={{ 'aria-label': 'Cypher query', spellCheck: false }}
      sx={{
        alignSelf: 'center',
        ...cypherInputSx,
        color: readOnly ? 'text.secondary' : 'text.primary',
        transition: 'color 150ms ease-out',
      }}
    />
  );
}

/** The box's one action: ask when there is a question, otherwise run. */
function SubmitButton({
  asking = false,
  disabled,
  onSubmit,
}: {
  asking?: boolean;
  disabled: boolean;
  onSubmit: () => void;
}) {
  return (
    <Tooltip title={asking ? 'Ask (Enter)' : `Run query (${RUN_SHORTCUT})`}>
      <span style={{ flexShrink: 0 }}>
        <IconButton
          aria-label={asking ? 'Ask' : 'Run query'}
          onClick={onSubmit}
          disabled={disabled}
          size="small"
          sx={primaryButtonSx}
        >
          {asking ? (
            <AutoAwesome fontSize="small" />
          ) : (
            <PlayArrow fontSize="small" />
          )}
        </IconButton>
      </span>
    </Tooltip>
  );
}

/** Seconds since a generation started, so a long wait reads as progress. */
function Elapsed({ since }: { since: number }) {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(performance.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  const seconds = Math.max(0, Math.floor((now - since) / 1000));
  return (
    <Typography
      variant="caption"
      aria-live="off"
      sx={{
        color: 'text.secondary',
        flexShrink: 0,
        fontVariantNumeric: 'tabular-nums',
      }}
    >
      Generating · {seconds}s
    </Typography>
  );
}
