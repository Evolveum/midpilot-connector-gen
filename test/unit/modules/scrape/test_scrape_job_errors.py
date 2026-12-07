# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Job errors a scrape records for documentation it could not process."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.documents import SavedDocumentation
from src.documents.processing.schema import ChunkProcessingError
from src.modules.scrape.schema import ScrapeRequest
from src.modules.scrape.service import _run_scrape_async

FAILING_URL = "https://example.test/docs/failing"
PARTIAL_URL = "https://example.test/docs/partial"


@pytest.mark.asyncio
async def test_processing_failures_keep_exception_text_out_of_job_errors() -> None:
    async def scrape_two_documentations(**kwargs):
        for url in (FAILING_URL, PARTIAL_URL):
            await kwargs["on_documentation_scraped"](SavedDocumentation(url=url, content="text"))
        return []

    async def process(documentations, **kwargs):
        if documentations[0].url == FAILING_URL:
            raise RuntimeError("internal processing detail")
        return [], [ChunkProcessingError(url=PARTIAL_URL, chunk_index=2, error="internal chunk detail")]

    fake_config = SimpleNamespace(
        scrape_and_process=SimpleNamespace(
            forbidden_url_parts=[],
            max_concurrent=1,
            max_scraper_iterations=1,
            chunk_length=1_000,
        ),
    )
    append_job_error = AsyncMock()

    with (
        patch("src.modules.scrape.service.config", fake_config),
        patch("src.modules.scrape.service.get_base_domain", return_value="example.test"),
        patch("src.modules.scrape.service.scraper_loop", side_effect=scrape_two_documentations),
        patch("src.modules.scrape.service.process_all_documentations", side_effect=process),
        patch("src.modules.scrape.service.update_job_progress", new_callable=AsyncMock),
        patch("src.modules.scrape.service.append_job_error", new=append_job_error),
    ):
        await _run_scrape_async(
            ScrapeRequest(starter_links=[FAILING_URL], application_name="Example", skip_cache=True),
            job_id=uuid4(),
        )

    # Job errors are shown to the user; the failure text reaches only the log.
    assert [call.args[1] for call in append_job_error.await_args_list] == [
        f"Documentation processing failed for {FAILING_URL}",
        f"Chunk 2 of {PARTIAL_URL} skipped after failure",
    ]
