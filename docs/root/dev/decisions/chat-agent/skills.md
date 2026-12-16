# Chat agent: skills and plugins (`AGT`)

How Agent Plugins packages and their skills are identified, enabled, rendered
and bound to tools. Part of the [chat agent log](../chat-agent.md); IDs are
shared across its files. Storage decisions are in the
[report store log](../report-store.md) (STO-006 – STO-010).

Primary code: `reporting/services/plugin_packages.py`,
`reporting/services/mcp_builtins/plugins.py`,
`reporting/services/mcp_runtime.py`. Operator docs:
`docs/root/install/agent-plugins.md`.

<!-- decision-index -->
| ID | Decision |
|----|----------|
| [AGT-039](#agt-039) | A rendered skill is two messages: static instructions, then its inputs |
| [AGT-040](#agt-040) | A package and a skill each have one identity |
| [AGT-041](#agt-041) | Whether a skill is on is an operator's choice, not package content |
| [AGT-042](#agt-042) | Seizu's own tools are named like any other MCP server's |
| [AGT-053](#agt-053) | One converter writes `allowed-tools`, and the parser reports the other spellings |
| [AGT-061](#agt-061) | Agent Skill `allowed-tools` is a dependency declaration in Seizu |
| [AGT-062](#agt-062) | A resource listing is a catalogue of skills, not of files |
<!-- /decision-index -->

<a id="agt-039"></a>

## AGT-039 — A rendered skill is two messages: static instructions, then its inputs

**Applies to:** `render_skill_parts`, `render_skill_inputs`,
`mcp_runtime._get_prompt_core`, `plugin_packages.parse_package`

`prompts/get` returns the skill body unchanged, then this invocation's argument
values as a second message; the skill refers to values by name.

**Why:** a template in the portable `SKILL.md` (`{% $repo %}`) is read literally
by any consumer without Seizu's extension, and the sandbox materializes raw
package bytes, so a sub-agent re-reading `SKILL.md` saw placeholders. The body
must travel unchanged.

Substitution still runs, so old-style packages render as before, with a
non-blocking `templated_skill_body` warning on publish. Legacy skillset
projections are exempt, and the legacy REST render still returns the body alone
(its skills inline their values, and callers parse that response).

**Not a caching change:** a rendered skill arrives as a tool result at the tail,
and only `Prompt.description` reaches the system prompt. Don't cite caching for
this.

<a id="agt-040"></a>

## AGT-040 — A package and a skill each have one identity

**Applies to:** `plugin_packages.derive_seizu_id`, `SeizuPluginExtension`,
`PluginCreateRequest`, `PluginSkillEditor.tsx`

A plugin's Seizu id derives from the package `name` and a skill's from its
portable name (hyphens and dots → underscores; must be a valid MCP name
component). There are no `skillsetId`/`skillId` fields — the extension forbids
unknown keys, so stating one is refused. The `com.mappedsky.seizu` extension is
optional, so a stock Agent Plugins 1.0 package installs unmodified. A name that
derives nothing valid (leading digit, over 31 characters) is refused at publish
and create, naming the constraint.

**Why:** a separate immutable id beside the portable name meant two names with
nothing keeping them related. To change an id, rename the package or skill
directory.

**Known trade:** a derived id could adopt a legacy skillset whose id matches
exactly (STO-009 used an explicit same-ID binding). Accepted while the legacy
surface lasts one release; if it is extended, restore the check before
derivation, not the field. Revisions stating either field cannot be restored;
the fields were never released, and that history was discarded.

<a id="agt-041"></a>

## AGT-041 — Whether a skill is on is an operator's choice, not package content

**Applies to:** `SeizuSkillExtension.enabled`, `publish_plugin`,
`set_plugin_skill_enabled`, `PUT /api/v1/plugins/{id}/skills/{skill_id}`,
`PluginDef.skills`

Enablement is store state: skills a revision introduces start on, publishing
carries existing values forward, and operators change them through the API,
CLI, seed or detail dialog. A package carrying `enabled` is refused.

**Why:** no other consumer reads it, and it sat on the wrong side of the
authoring/runtime line — disabling a skill meant publishing a revision while the
plugin itself was toggled at runtime. Outside the package there is nothing to
reconcile when a revision disagrees with an operator.

**Don't:** reintroduce it as a "default for first install" — that makes a
package's meaning depend on whether the store had seen it before.

<a id="agt-042"></a>

## AGT-042 — Seizu's own tools are named like any other MCP server's

**Applies to:** `plugin_packages.mcp_tool_ref`, `SEIZU_MCP_SERVER_NAME`,
`_resolve_plugin_allowed_tools`

`allowed-tools` entries are `mcp__<server>__<tool>`, with Seizu as the reserved
server `seizu` (`mcp__seizu__graph__query`). Non-MCP tokens (`Read`,
`Bash(git:*)`) are the consumer's built-ins, preserved and never resolved.

**Why:** packages mixed bare `graph__query`, a Seizu-only `mcp:<server>/<tool>`,
and internal `ext__<proxy>__<tool>`. `mcp__<server>__<tool>` is the ecosystem's
form (Claude Code's permission syntax), and neither skills spec defines one.

**Seizu keeps its own meaning of the field:** a dependency, not a pre-approval.
A skill is *absent* for a user missing any listed tool, and the field grants
nothing (AGT-002, AGT-061). A package listing tools defensively elsewhere becomes
unavailable here if any one is missing.

**Don't:** resolve bare names as Seizu tools "for convenience" — a second
spelling that collides with the built-in names the spec's own example uses.

<a id="agt-053"></a>

## AGT-053 — One converter writes `allowed-tools`, and the parser reports the other spellings

**Applies to:** `plugin_packages.allowed_tool_entry`, `_allowed_tool_diagnostics`,
`routes/skillsets._legacy_skill_markdown`, `legacy_skillset_package`,
`report_store.reconcile_legacy_projection`, `src/pluginAuthoring.toolDeclaration`

Three internal writers (the legacy projection, the legacy skill routes behind
`skillsets__*`, and the plugin editor's tool picker) emitted internal spellings
after AGT-042. Those resolve to nothing and report nothing missing, so the skill
listed and rendered with an empty `tools_required` — every projected skill lost
every dependency, the authoring skill included.

- **Every writer goes through `allowed_tool_entry`** (idempotent, qualifies only Seizu-shaped names); the frontend mirror is `toolDeclaration`, and the editor normalizes on load, so a stale skill heals on save.
- **`parse_package` warns on what it will not resolve:** a bare Seizu name, an `ext__…` name, or an `mcp__<server>__…` whose server `mcp.json` doesn't declare. A wrong declaration is not a broken package, but must not be invisible.
- **The projection is reconciled at startup**, republishing when its digest moves; a package published over it is left alone.
- **Legacy `ext__<proxy>__<tool>` stays as written:** a skillset cannot carry `mcp.json`, and synthesizing one would make http upstreams unavailable (`mcp.json` accepts only https or loopback).
- **The seed ships skills as packages**, which let `dependency_provenance` declare the deps MCP. `seizu export` writes an authored package as a package, not a lossy skillset; only projection-marked packages export as skillsets.
- **Advertise what you declare.** Under progressive disclosure the agent chooses from descriptions and triggers. `reports__delete` was declared only by the create/update skill, so asked to delete a report the agent found no such capability and never loaded the skill. There is now a `delete-reports` skill.

**Don't:** re-derive qualified names at call sites.
`allowed_tools_contract_test.py` drives every writer from the built-in registry,
and `seed_config_test.py` resolves every seeded declaration.

<a id="agt-061"></a>

## AGT-061 — Agent Skill `allowed-tools` is a dependency declaration in Seizu

**Applies to:** `plugin_packages.py`, `mcp_runtime._resolve_plugin_allowed_tools`

For tools Seizu recognizes, `allowed-tools` means the skill requires and
discloses them; the skill is hidden for a user whose tool listing lacks one.
Unknown tokens are kept and ignored. An MCP reference resolves only to an
operator-configured proxy, never the package's endpoint, under
`MCP_EXTERNAL_PLUGIN_URL_MATCH_MODE`: `none` (default) binds the equally named
proxy, `lax` prefers a URL alias then falls back to the name, `strict` requires
exactly one URL alias match. Every mode requires the user's discovered inventory
to contain the exact remote tool.

**Why:** `tools_required` already meant this, and a second Seizu-only field
would drift; reading it as a permission would contradict AGT-002. The proxy
configuration is the execution boundary, and a package's URL is
deployment-specific metadata that neither grants access nor picks a destination.

<a id="agt-062"></a>

## AGT-062 — A resource listing is a catalogue of skills, not of files

**Applies to:** `mcp_runtime.list_plugin_resources_for_user`,
`list_plugin_resource_templates_for_user`, `mcp_server._handle_list_resources`

`resources/list` returns one resource per enabled skill (SKILL.md URI, title,
description, declared `allowed-tools`). `resources/templates/list` advertises
`seizu://plugins/{plugin_id}/versions/{revision}/files/{path}`, and
`resources/read` accepts any file of a published revision.

**Why:** a caller decides relevance from a skill's identity and description;
its other files are named by its instructions. Enumerating files made listings
scale with `plugins × files`, cost a query per plugin, and would have needed
pagination.

**Don't:** resolve `allowed-tools` against the caller's inventory here — that
fans out to every external proxy on a catalogue read; availability is decided at
render (AGT-002, AGT-061). **Don't** re-add file enumeration: the template is the
discovery mechanism.
