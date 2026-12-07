# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.jobs import job_input_reference
from src.modules.scrape.router import scrape_documentation
from src.modules.scrape.schema import ScrapeRequest


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("request_version", "discovery_input", "expected_version"),
    [
        pytest.param({"application_version": "2.0"}, None, "2.0", id="explicit"),
        pytest.param({}, {"applicationVersion": "LATEST"}, "LATEST", id="from-discovery"),
        pytest.param({}, {}, "current", id="default-without-discovery"),
    ],
)
async def test_scrape_documentation_resolves_the_application_version(
    request_version, discovery_input, expected_version
):
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.update_session = AsyncMock()
    mock_repo.get_session_data = AsyncMock(return_value=discovery_input)

    with (
        patch("src.modules.scrape.router.SessionRepository", return_value=mock_repo),
        patch("src.modules.scrape.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
    ):
        job_id = uuid4()
        session_id = uuid4()
        mock_schedule.return_value = job_id
        request = ScrapeRequest(
            starter_links=["https://example.com/docs"], application_name="test-app", **request_version
        )
        resolved_input = request.model_copy(update={"application_version": expected_version}).model_dump(by_alias=True)

        response = await scrape_documentation(request, session_id, db=MagicMock())

        assert response.jobId == job_id
        mock_repo.session_exists.assert_awaited_once_with(session_id)
        if discovery_input is None:
            mock_repo.get_session_data.assert_not_awaited()
        else:
            mock_repo.get_session_data.assert_awaited_once_with(session_id, "discoveryInput")
        mock_schedule.assert_awaited_once_with(
            db=mock_repo.db,
            job_type="scrape.getRelevantDocumentation",
            input_payload=resolved_input,
            worker=ANY,
            worker_args=(job_input_reference(), session_id),
            initial_stage="queue",
            initial_message="Queued scraping job",
            session_id=session_id,
            session_result_key="scrapeOutput",
        )
        mock_repo.update_session.assert_awaited_once_with(
            session_id, {"scrapeJobId": str(job_id), "scrapeInput": resolved_input}
        )
