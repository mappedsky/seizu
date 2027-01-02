"""The tool a chat agent uses to hand work to another agent.

``agent__delegate`` is ``chat_only`` and starts a full chat agent on one task
(:mod:`reporting.services.chat_subagent`).
"""

from typing import Any

from reporting.authnz import CurrentUser
from reporting.authnz.permissions import Permission
from reporting.services.mcp_builtins.base import BuiltinGroup, BuiltinTool

GROUP = "agent"
DELEGATE_TOOL = f"{GROUP}__delegate"


async def _handle_delegate(args: dict[str, Any], current_user: CurrentUser | None) -> Any:
    from reporting.services import chat_subagent

    task = str(args.get("task") or "").strip()
    if not task:
        return {"error": "task is required"}
    return await chat_subagent.run_subagent(
        task,
        context=str(args.get("context") or "").strip(),
        current_user=current_user,
    )


GROUP_DEF = BuiltinGroup(
    name=GROUP,
    tools=[
        BuiltinTool(
            name=DELEGATE_TOOL,
            group=GROUP,
            description=(
                "Hand one self-contained task to a separate agent and get back only its result. The agent has the "
                "same skills, tools and sandbox as you, but starts knowing nothing of this conversation and cannot "
                "delegate further. Use it for work that takes many steps or reads a lot of material you do not need "
                "to see yourself; call it several times in one reply to run independent tasks side by side. Do "
                "anything that takes a few calls yourself: starting an agent costs more than that."
            ),
            input_schema={
                "type": "object",
                "properties": {
                    "task": {
                        "type": "string",
                        "description": (
                            "What to find out or do, and exactly what to report back. Must make sense on its own: "
                            "name the resources, identifiers and saved files it concerns. Say what is wanted "
                            "rather than how: leave the choice of tools and steps to the agent."
                        ),
                    },
                    "context": {
                        "type": "string",
                        "description": "Facts you already established that the agent needs and would otherwise redo.",
                    },
                },
                "required": ["task"],
            },
            required_permissions=[Permission.CHAT_TOOLS_CALL.value],
            handler=_handle_delegate,
            chat_only=True,
            # Starting an agent changes nothing; each change the agent then
            # makes asks for its own approval.
            chat_safe_without_confirmation=True,
            always_disclosed=True,
        ),
    ],
)
