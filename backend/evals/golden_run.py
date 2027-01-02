"""Run the golden questions with the configured model, on made-up data only.

Usage, from backend/ with the agent service running:
    python -m evals.golden_run --out report.json [--only Q51,Q52]

Questions run in a throwaway database; your records and outside accounts are never touched.
It costs model calls: roughly three per question.
"""

import argparse
import asyncio
import json
from pathlib import Path

from app.core.agent_client import build_agent_client
from app.core.config import get_settings
from app.modules.evaluation.service import load_dataset, run_question, summarise_run


async def run(out: Path, only: set[str], pause: float) -> None:
    settings = get_settings()
    agent = build_agent_client(settings)
    dataset = [i for i in load_dataset() if not only or i["id"] in only]
    results = json.loads(out.read_text(encoding="utf-8"))["results"] if out.exists() else {}
    for item in dataset:
        if item["id"] in results:
            continue
        for attempt in (1, 2, 3):
            try:
                results[item["id"]] = await run_question(item, agent, settings)
                break
            except Exception as exc:  # a model limit or outage: wait, then try again
                print(f"{item['id']} attempt {attempt} failed: {type(exc).__name__}", flush=True)
                await asyncio.sleep(40 * attempt)
        if record := results.get(item["id"]):
            print(f"{item['id']} score {record['llm_score']} {record['latency_ms']} ms", flush=True)
            summary = summarise_run(dataset, results)
            out.write_text(
                json.dumps({"summary": summary, "results": results}, indent=1), encoding="utf-8"
            )
        await asyncio.sleep(pause)
    print(json.dumps(summarise_run(dataset, results), indent=1))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--only", default="", help="comma separated question ids")
    parser.add_argument("--pause", type=float, default=3.0, help="seconds between questions")
    options = parser.parse_args()
    asyncio.run(run(options.out, set(filter(None, options.only.split(","))), options.pause))


if __name__ == "__main__":
    main()
