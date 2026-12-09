# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Digester relation endpoints."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Body, Path, Query
from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.responses import MessageResponse, build_typed_job_status_response
from src.core.db import DbSession
from src.database.repositories.session_repository import SessionRepository
from src.jobs.schema import JobCreateResponse, JobStatusMultiDocResponse
from src.modules.digester import orchestration, results
from src.modules.digester.schemas import RelationsOverride, RelationsResponse
from src.session.access import ensure_session_exists, resolve_session_job_id
from src.shared.session_keys import RELATIONS

router = APIRouter(tags=["Digester: Relations"])


class RelationsJobStatusResponse(JobStatusMultiDocResponse):
    """Job status with its finished result exposed in OpenAPI."""

    result: Optional[RelationsResponse] = Field(
        default=None, description="Extracted relations when the job is finished."
    )


@router.post(
    "/{session_id}/relations",
    response_model=JobCreateResponse,
    summary="Extract relations between object classes",
)
async def extract_relations(
    session_id: UUID = Path(..., description="Session ID"),
    skip_cache: bool = Query(False, alias="skipCache", description="Whether to skip cached data"),
    db: AsyncSession = DbSession,
):
    """
    Extract relations between object classes from documentation.
    Loads object classes from session.

    NOTE: We dont need to await documentation here, as it should have already been awaited during object class extraction.
    """
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    job_id = await orchestration.schedule_relations_extraction(
        db=db,
        repo=repo,
        session_id=session_id,
        skip_cache=skip_cache,
    )

    return JobCreateResponse(jobId=job_id)


@router.get(
    "/{session_id}/relations",
    response_model=RelationsJobStatusResponse,
    summary="Get relations extraction status",
)
async def get_relations_status(
    session_id: UUID = Path(..., description="Session ID"),
    jobId: Optional[UUID] = Query(None, description="Job ID (optional)"),
    db: AsyncSession = DbSession,
):
    """
    Get the status of relations extraction job.
    """
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    resolved_job_id = await resolve_session_job_id(
        repo,
        session_id,
        jobId,
        session_key=RELATIONS.job_id,
        job_label="relations",
    )

    return await build_typed_job_status_response(resolved_job_id, RelationsResponse, RelationsJobStatusResponse)


@router.put(
    "/{session_id}/relations",
    response_model=MessageResponse,
    summary="Override relations data",
)
async def override_relations(
    session_id: UUID = Path(..., description="Session ID"),
    relations: RelationsOverride = Body(..., description="Relations data as JSON"),
    db: AsyncSession = DbSession,
):
    """
    Manually override the relations data.
    """
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    await results.store_relations_override(repo, session_id, relations.model_dump(by_alias=True, mode="json"))

    return {"message": "Relations overridden successfully", "sessionId": session_id}
