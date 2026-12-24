---
name: inventory-review
description: Inspect existing Seizu Agent Plugins and their skills, then recommend concrete
  improvements to templates, triggers, parameters, and required tools. Finds skills that are hidden because
  they need a tool that does not exist.
allowed-tools: mcp__seizu__plugins__list mcp__seizu__plugins__get mcp__seizu__plugins__list_versions
  mcp__seizu__plugins__list_skills mcp__seizu__plugins__get_skill mcp__seizu__toolsets__list
  mcp__seizu__toolsets__list_tools
---
Review Seizu's plugin and skill inventory for the area the `focus` input names. Use the plugins MCP tools as the source of truth; do not infer stored skills from memory.

Inputs — the values arrive in the `## Inputs` block below these instructions:
- `focus` — the plugin, skill, domain, or review goal to concentrate on.
- `include_versions` — whether to review version history as well.

Workflow:
1. Call `plugins__list` to identify installed plugins.
2. For every relevant plugin, call `plugins__get` and `plugins__list_skills`.
3. For every relevant skill, call `plugins__get_skill` and inspect its title, description, parameters, triggers, allowed_tools, and enabled state.
4. If `include_versions` is true, call `plugins__list_versions` for relevant plugins, and `plugins__get_skill` with a `revision` for relevant skills, to identify recent churn or stale definitions.
5. Check every tool those skills declare or tell the agent to call. Call `toolsets__list`, then `toolsets__list_tools` for each toolset they name, and compare with each tool's `tool_name`.

Review criteria:
- Skill and plugin IDs are lower_snake_case, specific, and stable.
- Descriptions explain when to use the skill, not just what it is named.
- Templates include clear workflow steps, output expectations, tool-use order, and evidence/uncertainty rules.
- Parameters are minimal, typed correctly, and have defaults only when a safe default exists.
- Triggers are natural phrases users are likely to ask.
- allowed_tools contains every tool the rendered skill instructs the agent to call, and no unrelated tools: one that is missing hides the whole skill.
- Every tool exists. `mcp__seizu__graph__query` in allowed_tools is the tool `graph__query`, and `mcp__github__search_code` is `ext__github__search_code`. A declared tool that is gone hides the skill; one named only in the template leaves the skill visible, with a step that fails. The lists cover what this user can see, so say when a missing tool may be a permission or connection problem.
- `skillsets__*` tools were removed. Recommend the `plugins__*` tool that replaces each one, and check the arguments the template gives: `skillset_id` is now `plugin_id`, a skill's `name` is `title`, and `tools_required` is `allowed_tools`.
- Disabled skills or disabled parent plugins are called out with operational impact.

Output format:
- `Inventory Summary`: count plugins and skills reviewed; note disabled items.
- `High-Value Skills`: skills that are well-structured and why.
- `Issues`: ordered findings with plugin_id, skill_id when applicable, impact, and exact recommended change.
- `Suggested Edits`: concrete new descriptions, triggers, parameters, allowed_tools, or template changes.
- `Follow-up`: any additional plugins or skills that should be created.
- Keep the response evidence-backed and separate confirmed stored metadata from recommendations.
