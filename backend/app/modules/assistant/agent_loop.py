"""A bounded act, read the result, decide loop.

Only look-ups run between steps. A change is never carried out here: it ends the loop and
waits for the recruiter's Confirm like any other.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from app.core.agent_client import AgentAssistantTurnDTO
from app.modules.assistant.applicants import Reply
from app.modules.assistant.intents import (
    asks_about_replies,
    only_announces,
    only_asks,
    says_not_to,
)
from app.modules.assistant.tools import CHANGES_DATA, ToolContext, join_replies, run_tools

MAX_STEPS = 3
_CALL_IT_NOW = (
    "You said you would do this but called no function. Put the function in tool_calls now, "
    "or answer the question itself."
)

Ask = Callable[[list[str]], Awaitable[AgentAssistantTurnDTO]]


def _did_nothing(answer: AgentAssistantTurnDTO) -> bool:
    changes_a_job = (
        answer.should_create_job
        or answer.should_update_requirements
        or answer.should_generate_jd
        or answer.should_publish_job
        or answer.desired_job_status
    )
    return (
        not answer.tool_calls
        and not changes_a_job
        and only_announces(answer.assistant_reply)
    )


async def run_agent_loop(
    ask: Ask, context: Callable[[list[str]], ToolContext], message: str
) -> tuple[AgentAssistantTurnDTO, Reply | None]:
    """Returns the model's last answer and what the functions it chose replied."""
    gathered: list[Reply] = []
    done: list[dict[str, Any]] = []
    may_change = not (only_asks(message) or says_not_to(message))
    for step in range(1, MAX_STEPS + 1):
        results = [reply.text for reply in gathered]
        answer = await ask(results)
        if step == 1 and _did_nothing(answer):
            answer = await ask([_CALL_IT_NOW])
        calls = [
            call
            for call in answer.tool_calls
            if call not in done and (may_change or call.get("name") not in CHANGES_DATA)
        ]
        # The model has no mail in its data, so it must not answer this from memory.
        if step == 1 and asks_about_replies(message):
            if all(call.get("name") != "read_replies" for call in calls):
                calls.append({"name": "read_replies"})
        reply = await run_tools(context(results), calls)
        if reply is not None:
            gathered.append(reply)
        done += calls
        # Outsiders' email text never feeds a further step.
        only_looked = all(
            call.get("name") not in CHANGES_DATA | {"read_replies"} for call in calls
        )
        if not (answer.continue_after_tools and calls and only_looked and step < MAX_STEPS):
            break
    return answer, join_replies(gathered)
