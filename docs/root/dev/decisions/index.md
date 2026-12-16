# Decision log

Why the code is the way it is. Each entry records a decision that is **not
recoverable from reading the code** — usually because the obvious alternative
was tried and measured, or because a subtle failure drove the design.

This exists so the rationale lives in one place per product area instead of
being re-encoded across `AGENTS.MD`, install docs, settings comments, and
docstrings. Install docs describe *what to configure*; these describe *why it
works that way*.

## Logs by area

| Area | Log | Covers |
|------|-----|--------|
| `CTX` | [Chat context and cost](chat-context.md) | Context windows, compaction, prompt caching, token budgeting |
| `AGT` | [Chat agent](chat-agent.md) | Orchestration, progressive disclosure, tool permissions, headless runs, skills, external MCP — split by topic under `chat-agent/` |
| `SBX` | [Sandbox](sandbox.md) | Delegation, sandbox lifecycle, tool binding, session memory |
| `SPC` | [Spaces](spaces.md) | Membership invariants, visibility, the overview pointer |
| `STO` | [Report store](report-store.md) | PostgreSQL persistence and SQL migrations |
| `WF` | [Workflows](workflows.md) | Temporal pipelines, cartography sync, remediation isolation |
| `QV` | [Query validation](query-validation.md) | The three validator layers and the fuzzing corpus |
| `AUTH` | [Authentication](authentication.md) | Identity resolution and the OIDC configuration guards |
| `UI` | [Frontend state](frontend-state.md) | StrictMode, derived state, the effect lint rule |

## Finding a decision

Each log opens with an index table of its entries, and `chat-agent.md` indexes
every `AGT` entry across its topic files. Every entry has an anchor named for
its ID, so `sandbox.md#sbx-004` links straight to it; or search headings with
`grep -rn '^## SBX-004' docs/root/dev/decisions/`.

## Referring to a decision

Every entry has a stable ID in its heading (`SBX-004`). Cite it rather than
restating the reasoning:

- **In code**, where a line looks wrong or arbitrary without the context:
  ```python
  # Written even when empty -- see SBX-006 in docs/root/dev/decisions/sandbox.md.
  ```
- **In `AGENTS.MD`**, as a pointer to read before changing that area.
- **In install docs**, only when an operator's configuration choice depends on
  it.

## Writing an entry

Entries are append-only in spirit: **allocate the next free number in the
area** and never renumber, because IDs are cited from code. A decision that is
later reversed keeps its ID, becomes a stub whose heading ends
`— superseded by SBX-0NN`, and keeps only the parts that still hold — a
dangling citation is worse than a stale one, but the full history is in git.

Use this shape:

```markdown
<a id="sbx-007"></a>

## SBX-007 — Short statement of the decision, in the present tense

**Applies to:** `reporting/services/mcp_builtins/sandbox.py`

What was decided, in a sentence or two.

**Why:** the reasoning, including the alternative that was rejected and what it
cost. Numbers where they exist — "measured 181k → 48k tokens across 4 samples"
beats "much cheaper".

**Don't:** the specific change that would silently undo this.
```

Three things make an entry worth writing:

1. **The alternative is more obvious than the choice.** If a reader would
   naturally write it the other way, say why that fails.
2. **There is evidence.** Measurements, a reproduced bug, a provider behaviour.
3. **It is still load-bearing.** Archaeology about code that no longer exists
   belongs in git history.

Routine choices that the code states plainly do not need an entry.

**Write it short.** Lead with the decision, keep the measurements and the
failure that drove it, and drop the narrative of how it was found. Bullets beat
paragraphs for a list of reasons.

## Keeping the logs consistent

`scripts/decision_logs.py` (a pre-commit hook) fails on a duplicate ID, an
entry without an **Applies to:** line, a link to an entry that names the wrong
file, and a citation anywhere in the repository of an ID no log defines.
`python3 scripts/decision_logs.py --fix` writes what is mechanical: the anchor
above each heading (followed by a blank line, which ends the raw HTML block), ID
order within a file, each log's index table between `<!-- decision-index -->`
markers, and link targets. Add an entry anywhere in its file and let `--fix`
place it.

A log that grows past what an agent can scan may be split into a directory of
topic files beside a landing page, as `chat-agent/` is. IDs do not change when
an entry moves; `--fix` repoints links to it, and the landing page's index
covers every file in the directory.

```{toctree}
:hidden:

chat-context
chat-agent
sandbox
spaces
report-store
workflows
query-validation
authentication
frontend-state
```
