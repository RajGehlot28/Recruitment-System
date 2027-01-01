"""Run every golden set with the configured AI model and print the results.

From backend/:  python -m evals.run
Uses backend/.env; with LLM_PROVIDER=gemini it calls the real model.
"""

import asyncio
import json

from app.core.agent_client import EmbeddedAgentClient
from app.core.config import get_settings
from app.modules.quality.runner import SUITES


async def main() -> None:
    agent = EmbeddedAgentClient(get_settings())
    for suite in SUITES.values():
        result = await suite(agent)
        print(
            json.dumps(
                {
                    "suite": result.suite,
                    "passed": f"{result.passed}/{result.total}",
                    "failures": result.failures,
                    **result.extra,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    asyncio.run(main())
