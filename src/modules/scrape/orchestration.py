# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""
Request/job orchestration for scrape operations.

Keeps the HTTP router focused on request parsing and session validation while
this module owns scrape request resolution, job scheduling, and session
job-pointer persistence.
"""

from uuid import UUID

from src.database.repositories.session_repository import SessionRepository
from src.jobs import job_input_reference, persist_job_pointer, schedule_coroutine_job
from src.modules.scrape import service
from src.modules.scrape.schema import ScrapeJobInput
from src.shared.job_types import JobType
from src.shared.session_keys import DISCOVERY, SCRAPE


async def resolve_scrape_request(
    request: ScrapeJobInput,
    repo: SessionRepository,
    session_id: UUID,
) -> ScrapeJobInput:
    explicit_input = request.model_dump(by_alias=True, exclude_unset=True)
    explicit_version = explicit_input.get("applicationVersion")

    if isinstance(explicit_version, str) and explicit_version.strip():
        return request.model_copy(update={"application_version": explicit_version.strip()})

    discovery_input = await repo.get_session_data(session_id, DISCOVERY.input) or {}
    if isinstance(discovery_input, dict):
        discovery_version = str(discovery_input.get("applicationVersion") or "").strip()
        if discovery_version:
            return request.model_copy(update={"application_version": discovery_version})

    current_version = str(request.application_version or "").strip()
    if current_version:
        return request.model_copy(update={"application_version": current_version})

    return request.model_copy(update={"application_version": "current"})


async def schedule_scrape_documentation(
    *,
    repo: SessionRepository,
    session_id: UUID,
    request: ScrapeJobInput,
) -> UUID:
    resolved_request = await resolve_scrape_request(request, repo, session_id)
    input_payload = resolved_request.model_dump(by_alias=True)

    job_id = await schedule_coroutine_job(
        db=repo.db,
        job_type=JobType.SCRAPE_RELEVANT_DOCUMENTATION,
        input_payload=input_payload,
        worker=service.fetch_relevant_documentation,
        worker_args=(job_input_reference(), session_id),
        initial_stage="queue",
        initial_message="Queued scraping job",
        session_id=session_id,
        session_result_key=SCRAPE.output,
    )

    await persist_job_pointer(repo, session_id, SCRAPE, input_payload, job_id)

    return job_id
