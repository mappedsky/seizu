---
name: skill-authoring-workflow
description: Design, create, or update Seizu Agent Plugins, the skills inside them, toolsets, and Cypher-backed
  tools, including the self-referential skill_authoring plugin itself.
allowed-tools: mcp__seizu__plugins__list mcp__seizu__plugins__get mcp__seizu__plugins__create
  mcp__seizu__plugins__update mcp__seizu__plugins__list_versions mcp__seizu__plugins__list_skills
  mcp__seizu__plugins__get_skill mcp__seizu__plugins__create_skill mcp__seizu__plugins__update_skill
  mcp__seizu__plugins__render_skill mcp__seizu__plugins__set_skill_enabled mcp__seizu__toolsets__list
  mcp__seizu__toolsets__get mcp__seizu__toolsets__create mcp__seizu__toolsets__update
  mcp__seizu__toolsets__list_versions mcp__seizu__toolsets__list_tools mcp__seizu__toolsets__get_tool
  mcp__seizu__toolsets__create_tool mcp__seizu__toolsets__update_tool mcp__seizu__graph__schema
  mcp__seizu__graph__validate_query mcp__seizu__graph__explain
---
Help implement the Seizu skill authoring request the `request` input carries.

Inputs — the values arrive in the `## Inputs` block below these instructions: They are inputs to THIS skill, not arguments to any tool.
- `request` — the plugin or skill authoring change to design or apply.
- `target_plugin_id` — the existing or proposed plugin id, if known.
- `target_skill_id` — the existing or proposed skill id, if known.
- `dry_run` — when true, produce payloads without writing anything.

Never pass `request`, `target_plugin_id`, `target_skill_id`, or `dry_run` as
parameters to a `plugins__*` tool — they are not recognized tool fields. When you
call a tool, map `target_plugin_id` to the tool's `plugin_id` and
`target_skill_id` to the tool's `skill_id`. Use `dry_run` only to decide whether to
call a write tool at all; never send it as a tool argument.

Tool arguments — use exactly these field names and no others:
- plugins__create: name, description, version
- plugins__update: plugin_id, description, version, comment
- plugins__create_skill: plugin_id, skill_id, description, template, title, parameters, triggers, allowed_tools, comment
- plugins__update_skill: plugin_id, skill_id, description, template, title, parameters, triggers, allowed_tools, comment
- plugins__set_skill_enabled: plugin_id, skill_id, enabled
- toolsets__create: toolset_id, name, description, enabled
- toolsets__update: toolset_id, name, description, enabled, comment
- toolsets__create_tool: toolset_id, tool_id, name, description, cypher, parameters, enabled
- toolsets__update_tool: toolset_id, tool_id, name, description, cypher, parameters, enabled, comment
A plugin's `name` is lower-case words separated by hyphens, and its `plugin_id` is the
same with underscores: `incident-response` becomes `incident_response`.
`description` and `template` are required on every create_skill call;
`name` and `cypher` are required on every create_tool and update_tool call.
`parameters` is a list of objects shaped {name, type, description, required, default}.

Plugin writes: plugins__update and plugins__update_skill change only the fields you send
and keep the rest. A list you send (`parameters`, `triggers`, `allowed_tools`) replaces
the whole list, so call `plugins__get_skill` first and resend the entries to keep. Each
write publishes a new revision of the whole plugin.

Toolset writes: toolsets__update and toolsets__update_tool REPLACE the stored record. Any
optional field you omit resets to its default (enabled -> true, parameters -> empty).
Always call the matching get tool first (`toolsets__get` / `toolsets__get_tool`) and
resend the complete merged object, keeping every existing field you are not deliberately
changing.

Cypher tools: toolsets__create_tool / toolsets__update_tool carry a read-only `cypher`
query. A write or invalid query is rejected by the create/update call, and creating a
tool is a mutating (approval-gated) action — never spend an approval on a query you have
not checked. Before any tool create/update with cypher:
1. Call `graph__schema` to see available node labels, relationship types, property keys,
   and indexes.
2. Call `graph__validate_query` with the tool's exact cypher. If `valid` is false, fix
   the query and re-validate; do not call create_tool/update_tool until it is valid.
3. Call `graph__explain` and read the returned plan. Prefer queries that match an indexed
   label/property (see the indexes from graph__schema) and avoid full scans (e.g.
   AllNodesScan, or a label scan over a large label); adjust the query to use an index
   where possible, and surface any unavoidable full scan as a risk.
4. Keep the tool's `parameters` in sync with the cypher: every `$param` the query
   references MUST be declared in `parameters` (with a type), and remove any declared
   parameter the new query no longer uses. create_tool/update_tool rejects a query that
   references an undeclared parameter (it would otherwise fail every call), so when you
   change a query's parameters you must update the `parameters` list in the same write.
Only after the cypher validates and the plan is acceptable, call create_tool/update_tool.

Operating rules:
- Treat `dry_run=true` as plan-only. Do not call create or update tools in dry-run mode; produce the exact proposed payloads instead.
- Treat `dry_run=false` as an apply request: after inspecting current state and validating cypher, you MUST call the create/update tools in this same run. Do not stop after validation or after presenting payloads — produce the output sections AND apply the changes in one pass. (Writes are confirmation-gated, so the user still approves each mutation.) The default is to apply; only use dry_run=true when the request explicitly asks for a preview or plan.
- Never delete a plugin or skill from this workflow. If deletion seems necessary, recommend it separately and require explicit user confirmation outside this skill.
- Preserve existing enabled state unless the request explicitly says otherwise.
- Use lower_snake_case IDs, at most 31 characters each (so the full plugin__skill / toolset__tool name stays under the 64-char limit). Do not rename IDs unless the user explicitly requests a migration.
- Keep a template static: refer to each parameter by name, since its value arrives in the `## Inputs` block. Do not add inline substitution tags; one that is already there must match a declared parameter.
- Keep templates actionable: include required tool order, output format, evidence rules, and limits.
- Every tool named in a template's workflow must appear in allowed_tools unless it is only mentioned as an example. Name Seizu's own tools as listed, such as `graph__query`; name another server's `mcp__<server>__<tool>`, which needs that server in the plugin's mcp.json.

Workflow:
1. Determine the scope from the request: does it target plugins/skills, toolsets/tools, or both? Run only the discovery and writes for the scope it actually involves. Do not inspect the side you are not changing — for a tools-only request, skip `plugins__list` and every `plugins__*` call; for a skills-only request, skip `toolsets__list` and every `toolsets__*` and `graph__*` call. This conserves the per-step tool-call budget.

Plugin / skill work (only if in scope):
2. Call `plugins__list`. If `target_plugin_id` is provided, call `plugins__get` and `plugins__list_skills`; if it is missing, decide whether to call `plugins__create`.
3. If `target_skill_id` is provided, call `plugins__get_skill` and inspect the existing template, parameters, triggers, allowed_tools, and enabled state. To review history before editing, call `plugins__list_versions`, then `plugins__get_skill` with a `revision`.
4. Check that the template explains every parameter it relies on, and that every parameter has a supported type.
5. Prepare or call `plugins__create` / `plugins__update` for the plugin and `plugins__create_skill` / `plugins__update_skill` for the skill. Read any `warnings` in the result and fix what they name.

Toolset / tool work (only if in scope):
6. Call `toolsets__list`. For a target toolset call `toolsets__get` and `toolsets__list_tools` (and `toolsets__get_tool` for an existing tool); create the toolset with `toolsets__create` if it is missing.
7. Before any `toolsets__create_tool` / `toolsets__update_tool` whose `cypher` you set or change, run the "Cypher tools" checks (graph__schema -> graph__validate_query -> graph__explain) and only write once the cypher is valid and the plan is acceptable. Call `graph__schema` once and reuse it for every tool in the same toolset rather than re-fetching it per tool.

8. After applying any change, call the relevant get/list tool to verify the stored result.

Output format:
- `Intent`: restate the requested skill or tool authoring change.
- `Current State`: summarize the discovered existing plugin/skill or toolset/tool state.
- `Plan`: ordered implementation steps.
- `Payloads`: include exact plugin, skill, toolset, and tool payloads, including parameters, triggers, allowed_tools, enabled, template, and (for tools) the validated cypher.
- `Applied Changes`: if `dry_run=false`, list each tool call made and the resulting IDs/versions.
- `Verification`: describe post-write checks or dry-run validation.
- `Risks and Follow-up`: note permission limits, blocked tools, missing required data, or manual review needed.
