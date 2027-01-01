"""Admin-only golden dataset evaluation of the chatbot."""

import logging
from typing import Annotated, Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Path
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_agent_client, require_roles
from app.core.agent_client import AgentClient, AgentError
from app.core.config import Settings, get_settings
from app.core.tenancy import Role, UserContext
from app.db.models import EvalResult
from app.db.repository import TenantScopedRepository
from app.db.session import get_db_session
from app.modules.evaluation.service import load_dataset, run_question, summarise_run

logger = logging.getLogger("hireflow.evaluation")
router = APIRouter(prefix="/api/v1/admin/eval", tags=["evaluation"])

Session = Annotated[AsyncSession, Depends(get_db_session, scope="function")]
Admin = Annotated[UserContext, Depends(require_roles(Role.ADMIN))]
RunId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,40}$")]
ItemId = Annotated[str, Path(pattern=r"^[A-Za-z0-9_-]{1,20}$")]


class RunItemRequest(BaseModel):
    item_id: str = Field(max_length=20)


class RemarkRequest(BaseModel):
    human_score: Literal[0, 0.5, 1] | None = None
    human_note: str = Field(default="", max_length=500)


async def _results(session: AsyncSession, user: UserContext, run_id: str) -> dict[str, EvalResult]:
    repo = TenantScopedRepository(session, user.tenant_scope, EvalResult)
    rows = await session.execute(repo.scoped_select().where(EvalResult.run_id == run_id))
    return {row.item_id: row for row in rows.scalars()}


async def _payload(session: AsyncSession, user: UserContext, run_id: str) -> tuple[list, dict]:
    dataset = load_dataset()
    results = {key: row.record for key, row in (await _results(session, user, run_id)).items()}
    return dataset, results


@router.get("/runs")
async def list_runs(session: Session, user: Admin) -> dict:
    rows = await session.execute(
        select(EvalResult.run_id)
        .where(EvalResult.organization_id == user.organization_id)
        .distinct()
    )
    return {"runs": sorted(rows.scalars())}


@router.get("/runs/{run_id}")
async def get_run(run_id: RunId, session: Session, user: Admin) -> dict:
    dataset, results = await _payload(session, user, run_id)
    models = [r["judge_model"] for r in results.values()]
    return {
        "run_id": run_id,
        "judge_model": models[-1] if models else "",
        "summary": summarise_run(dataset, results),
        "items": [{**item, "result": results.get(item["id"])} for item in dataset],
    }


@router.post("/runs/{run_id}/run-item")
async def run_item(
    run_id: RunId,
    body: RunItemRequest,
    session: Session,
    user: Admin,
    agent: Annotated[AgentClient, Depends(get_agent_client)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    item = next((i for i in load_dataset() if i["id"] == body.item_id), None)
    if item is None:
        raise HTTPException(status_code=404, detail="Unknown question.")
    # The slow part happens before the real database is touched.
    try:
        record = await run_question(item, agent, settings)
    except (AgentError, httpx.HTTPError, ValueError) as exc:
        logger.warning("Evaluation of %s failed: %s", body.item_id, exc)
        raise HTTPException(
            status_code=502,
            detail="The AI did not answer. Wait a minute and try again.",
        ) from exc

    row = (await _results(session, user, run_id)).get(item["id"])
    if row is None:
        repo = TenantScopedRepository(session, user.tenant_scope, EvalResult)
        repo.add_scoped(EvalResult(run_id=run_id, item_id=item["id"], record=record))
    else:
        # Running a question again keeps the reviewer's score.
        record["human_score"] = row.record.get("human_score")
        record["human_note"] = row.record.get("human_note", "")
        row.record = record
    await session.flush()
    dataset, results = await _payload(session, user, run_id)
    return {"result": record, "summary": summarise_run(dataset, results)}


@router.patch("/runs/{run_id}/items/{item_id}")
async def remark_item(
    run_id: RunId, item_id: ItemId, body: RemarkRequest, session: Session, user: Admin
) -> dict:
    row = (await _results(session, user, run_id)).get(item_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Run this question before scoring it.")
    row.record = {**row.record, "human_score": body.human_score, "human_note": body.human_note}
    await session.flush()
    dataset, results = await _payload(session, user, run_id)
    return {"result": row.record, "summary": summarise_run(dataset, results)}
