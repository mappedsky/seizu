# Query Console

The Query Console is an interactive Cypher editor accessible from the sidebar at `/app/query-console`.
It is designed for ad-hoc exploration of the Neo4j graph without requiring a saved report, and should be treated as a trusted-operator feature rather than a general viewer capability.

Only users with `query:execute` should have access to the console. For read-only consumers, prefer report panels with backend-signed report-query tokens.

## Layout

The console is split into three areas:

- **Side panel** (left, collapsible) — shows the database schema or query history; toggle between them with the icons in the panel header.
- **Result panel** (top right) — displays query results in Graph, Table, or Raw format.
- **Query editor** (bottom right) — a multi-line Cypher editor with a Run button.

Press **Ctrl+Enter** (or **Cmd+Enter** on macOS) to run the query without reaching for the mouse.

## Asking in Plain Language

When the chat assistant is enabled, the query box has a question field above the Cypher editor. Type a question such as *"Which S3 buckets are publicly readable?"* and press **Enter** (**Shift+Enter** for a new line) to generate a Cypher query for it. The one button below follows the question field: with a question in it, the button shows a sparkle and asks, and the Cypher is locked; with it empty, the button runs the Cypher. **Escape**, or the ✕ beside the question, clears it.

Generation is a single model call, not a chat conversation: nothing appears in your chat sessions. The model is given the graph's labels, relationship types and property keys, and the query it returns goes through the same validator as any ad-hoc query. If the validator rejects the query or flags labels, relationships or properties that do not exist, the model gets one chance to correct it.

While it works, the query box shows a progress line and the elapsed time. **Cancel** (or **Escape**) stops waiting and leaves your question in place.

- **A query that validates** is placed in the editor, saved to your query history together with the question, and run. The question sits above the query, with a short explanation of what the query matches and the model and reasoning level that wrote it.
- **A query that does not validate** is placed in the editor with the validator's errors, but not run. Edit it and run it yourself, or ask for a change.

**To change a query, ask again.** The query in the editor, including any edits you have made, is sent along with the question, so *"only the ones in production"* changes it rather than starting over. For an unrelated question, press **New query** (the **+** in the side panel's header) first. Running a query you have edited by hand drops the question above it, since it no longer describes what is running.

If a question cannot be answered, it stays in its field with the reason below it, and the query in the editor is left as it was.

### Choosing the model

Each [model profile](chat.md#model-profiles) has its own **Query console** settings, separate from chat's:

- **Offer in the query console** decides whether questions may run on the profile. When profiles exist but none is offered, the question field is hidden.
- **Model ID** is the model generation uses; empty runs the profile's primary model.
- **Reasoning** lists the levels the console offers for the profile, with one starred as the level questions start on. New profiles offer `low` only.

The picker beside the question lists every offered profile and level, and the console remembers your choice. When there is only one, one profile at one level, there is nothing to choose and the picker is not shown. The console starts on the default profile when it is offered, and otherwise on the first one offered. Generation answers in one call under a time limit, so a fast model at low reasoning usually serves best.

With no model profiles configured there is no picker, and `QUERY_GENERATION_MODEL` (default: `CHAT_LLM_MODEL`) and `QUERY_GENERATION_REASONING_EFFORT` (default `low`) apply. `QUERY_GENERATION_TIMEOUT_SECONDS` (default 50) bounds a generation, the correction call included; keep it under `API_REQUEST_TIMEOUT`.

Follow-up questions are kept in the same [history](#query-history) item as the query they refine. Generated runs are marked there with a sparkle icon and the question they were generated from; opening one shows the question again above the query.

Asking requires both `query:execute` and `chat:use`, and is controlled by `QUERY_GENERATION_ENABLED` (default `true`; it has no effect unless `CHAT_ENABLED` is also on).

## Side Panel

The collapsible left panel has two tabs, switched via icons in the panel header:

- **Database schema** (tree icon) — queries Neo4j on load to discover the current schema.
- **Query history** (clock icon) — shows your past queries, most recently run first, each with the history of its own runs.

When collapsed, both icons are visible as stacked buttons. Clicking either icon opens the panel on that tab. Clicking the active icon again closes the panel. The **+** beside them, **New query**, clears the query box and the results to start over; it is there whether the panel is open or collapsed.

### Database Schema

| Section | Source | Click action |
|---------|--------|--------------|
| **NODES** | `CALL db.labels()` | Runs a path query for that label: `MATCH path = (n:\`Label\`)-[r]-(m) RETURN path LIMIT 25` |
| **RELATIONSHIPS** | `CALL db.relationshipTypes()` | Runs a path query for that type: `MATCH path = (a)-[r:\`TYPE\`]->(b) RETURN path LIMIT 25` |
| **PROPERTY KEYS** | `CALL db.propertyKeys()` | Runs a node query for that property: `MATCH (n) WHERE n.\`key\` IS NOT NULL RETURN n LIMIT 25` |

Clicking any item inserts the generated query into the editor as a new query and runs it immediately.
Node labels are colour-coded using the same palette as the graph panel, so colours are consistent across the UI.

### Query History

The history tab lists your queries by day, most recently run first, 20 per page. Each item is one query and every version of it you have run: editing and running it again, or refining it with Ask, adds a run to the same item. A query you wrote is recorded only if it runs. One that Ask wrote is recorded once it validates, so it stays in the history even if it then fails to run.

- **New query**, or clicking an item in the schema tab, starts a new history item.
- **The arrow** beside a query shows its runs, newest first. The query you are working on is open already, with the run on screen marked in amber. A query you have run once has no arrow.
- **Each run** shows what it changed from the one before: added text is highlighted and removed text is struck through. The first run, and one that has little in common with the run before it, shows the whole query.
- An open query shows its latest five runs. **All runs** below them opens the **History** tab beside the results (Graph, Table, Raw), which lists every run, oldest ones loaded as you ask for them, with what each changed marked in the query. The tab is there for whatever query is on screen; running or opening anything goes back to its results.
- **Clicking a query** loads its latest run into the editor and re-runs it. **Clicking a run** does the same for that version. What you run next is added to that query's history.
- **Rename**, in the menu on each query, replaces its name, which starts as the first question or Cypher you ran.

Hovering over a row shows the full Cypher and when it ran, with a run's changes marked in place. Re-running a saved run does not add another.

History is private to your account — you cannot see queries run by other users.

## Result Tabs

Results are shown in up to three tabs depending on what the query returns:

| Tab | When shown | Description |
|-----|-----------|-------------|
| **Graph** | Only when the query returns graph-compatible data | Interactive node-link diagram. Clicking a node or relationship opens the detail panel. |
| **Table** | Always | Tabular view. Columns are auto-detected from the result shape — no specific return alias required. |
| **Raw** | Always | Full JSON response from the API. |

The console defaults to the Graph tab when the data supports it, otherwise the Table tab.

## Graph View

![graph view in the query console showing a node-link diagram with schema panel and Cypher editor](/images/graph-view.png)

The graph view is the same panel used in reports. It supports:

- **`RETURN path`** queries — Neo4j path objects are automatically unpacked into nodes and relationships.
- **Explicit map format** — `RETURN {nodes: [...], links: [...]}` with any alias (or none).

The graph opens in one of two layouts, and the switch at the bottom left changes between them:

- **Layers** — cards set out left to right along the direction of the relationships. Used when the cards would be readable.
- **Stars** — dots that settle by how they are connected, larger the more relationships they have. Used for larger graphs. The lines of a node with many relationships gather into branches; select a node to trace its own. More names appear as you zoom in.

Eight or more nodes of the same kind with the same relationships are drawn as one **stack** with its count. Select a stack to show its nodes; **Fold stacks** puts them back.

On a phone, layers run from top to bottom, and more is folded so that the cards stay readable: three alike make a stack, and in a larger graph so do nodes of the same kind with the same kinds of relationship. Selecting one of those stacks opens it into its nodes, or into smaller stacks of those alike.

To choose what is folded, select a node: under **Connections**, each relationship it has to two or more nodes of the same kind has **Fold** and **Expand**. Folding draws those nodes as a stack for each kind, still joined to everything they were.

The strip above the graph counts every node group and relationship type; select an entry to light it. **Find a node** lights the nodes whose name or id matches, and Enter goes to each match in turn. In a narrow panel the strip shows only the totals: the filter button opens the counts, and the magnifier opens the search.

A large graph takes a moment to lay out; Table and Raw can be used meanwhile. Above about 500 nodes and 500 relationships, counted after folding, the tab gives the totals instead of a graph, with **Draw anyway** for up to 1,500 nodes and 3,000 relationships; the page may not respond for a few seconds while it does, and new results ask again. A relationship counts as half a node, so fewer of one leaves room for more of the other. Results of more than 10,000 nodes and relationships together are not folded, and also give only the totals.

Selecting a node or relationship opens its details, with what a node is connected to and its properties. Select a connection to move to that node. Clicking the background, or pressing Escape, closes the details. On a small screen they open as a strip under the graph: tap it or drag it up for the rest, and swipe it down to close. Nodes can also be reached with Tab and opened with Enter.

## Table View

![table view in the query console showing CVE path results with schema panel and Cypher editor](/images/console-table-view.png)

The table view accepts any query return shape:

- `RETURN n.name AS name, n.org AS org` — named columns used directly.
- `RETURN n` — Neo4j node objects are unwrapped; properties become columns.
- `RETURN {key: value, ...}` — map values are unwrapped; keys become columns.

Nested objects (such as node or relationship values inside a path) are rendered in a human-readable format:
- Nodes → `(Label) name`
- Relationships → `[TYPE]`
- Paths → `(StartLabel) name → (EndLabel) name`

## Raw View

![raw view in the query console showing full JSON path objects](/images/console-raw-view.png)

The raw view shows the complete JSON response from the API. It is useful for inspecting the exact structure returned by a query — particularly for path objects, node properties, or debugging unexpected results.
