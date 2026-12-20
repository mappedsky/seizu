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
| `AGT` | [Chat agent](chat-agent.md) | Orchestration, progressive disclosure, tool permissions, headless runs, skills, external MCP |
| `SBX` | [Sandbox](sandbox.md) | Delegation, sandbox lifecycle, tool binding, session memory |
| `SPC` | [Spaces](spaces.md) | Membership invariants, visibility, the overview pointer |
| `STO` | [Report store](report-store.md) | PostgreSQL persistence and SQL migrations |
| `WF` | [Workflows](workflows.md) | Temporal pipelines, cartography sync, remediation isolation, graph sync |
| `QV` | [Query validation](query-validation.md) | The three validator layers and the fuzzing corpus |
| `AUTH` | [Authentication](authentication.md) | Identity resolution and the OIDC configuration guards |
| `UI` | [Frontend state](frontend-state.md) | StrictMode, derived state, the effect lint rule |
| `GE` | [Graph engines](graph-engines.md) | Neo4j and ArcadeDB: the engine setting, element ids, plan reading, the dev lockdown |

## Finding a decision

Every decision is its own file, at a path its ID determines: the lowercase
prefix, then the lowercase ID. `SBX-004` is `sbx/sbx-004.md`, `AGT-021` is
`agt/agt-021.md`. Given a citation, open that file; there is no need to read a
whole area. Each area page above opens with an index table of its entries
(`chat-agent.md` groups its tables by topic), which is the place to browse.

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
area** (the highest file in its directory, plus one) and never renumber,
because IDs are cited from code. A decision that is
later reversed keeps its ID, becomes a stub whose heading ends
`— superseded by SBX-0NN`, and keeps only the parts that still hold — a
dangling citation is worse than a stale one, but the full history is in git.

Use this shape, in `sbx/sbx-007.md`:

```markdown
# SBX-007 — Short statement of the decision, in the present tense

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

`scripts/decision_logs.py` (a pre-commit hook) fails on an entry file not named
for the ID in its heading, an entry without an **Applies to:** line, an area page
that doesn't list each of its entries exactly once, a link to an entry that
doesn't point at its file, and a citation anywhere in the repository of an ID no
entry defines. `python3 scripts/decision_logs.py --fix` writes the index tables
and repoints links. After adding an entry, run it: it adds the row to an area
page with one index table. `chat-agent.md` has a table per topic, so add the
new row under the right topic yourself, and `--fix` keeps its title current.

Each area page includes its entries with a glob toctree (`sbx/*`), so a new file
needs no toctree edit.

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
