# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.responses import build_typed_job_status_response
from src.core.db import DbSession
from src.database.repositories.session_repository import SessionRepository
from src.jobs.schema import JobCreateResponse
from src.modules.scrape import orchestration
from src.modules.scrape.schema import ScrapeJobStatusResponse, ScrapeRequest, ScrapeResult
from src.session.access import ensure_session_exists, resolve_session_job_id
from src.shared.session_keys import SCRAPE

router = APIRouter()


# Scrape Operations
@router.post(
    "/{session_id}/scrape",
    response_model=JobCreateResponse,
    summary="Scrape documentation from URLs",
)
async def scrape_documentation(
    req: ScrapeRequest,
    session_id: UUID = Path(..., description="Session ID"),
    skip_cache: bool = Query(
        False,
        alias="skipCache",
        deprecated=True,
        description="Sent by midPoint. Accepted and ignored; use skipCache in the request body.",
    ),
    db: AsyncSession = DbSession,
):
    """
    Enqueue a job to scrape documentation from provided URLs.
    The scraped documentation will be stored in the session.
    """
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    job_id = await orchestration.schedule_scrape_documentation(
        repo=repo,
        session_id=session_id,
        request=req,
    )

    return JobCreateResponse(jobId=job_id)


@router.get(
    "/{session_id}/scrape",
    response_model=ScrapeJobStatusResponse,
    summary="Get scrape job status",
    response_model_exclude_unset=True,
)
async def get_scrape_status(
    session_id: UUID = Path(..., description="Session ID"),
    jobId: Optional[UUID] = Query(None, description="Job ID (optional)"),
    db: AsyncSession = DbSession,
):
    """
    Get the status of documentation scraping job.
    """
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    jobId = await resolve_session_job_id(
        repo,
        session_id,
        jobId,
        session_key=SCRAPE.job_id,
        job_label="scrape",
    )

    return await build_typed_job_status_response(jobId, ScrapeResult, ScrapeJobStatusResponse)
