# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from typing import Annotated, List, Optional

from pydantic import BaseModel, Field, StringConstraints

from src.core.schema import CamelCaseModel, StrictRequestModel
from src.jobs.schema import JobStatusIterationResponse
from src.session.schema import Documentation

__all__ = [
    "RelevantLinks",
    "ScrapeJobInput",
    "ScrapeJobStatusResponse",
    "ScrapeRequest",
    "ScrapeResult",
]


HttpLink = Annotated[str, StringConstraints(pattern=r"^\s*[hH][tT][tT][pP][sS]?://\S")]

_IGNORED = "Sent by midPoint 4.11 and later. Accepted and ignored."


class ScrapeJobInput(CamelCaseModel):
    """
    Input of the scrape job, also as stored by earlier releases.
    """

    starter_links: List[str] = Field(..., description="Initial URLs to scrape")
    application_name: str = Field(..., description="Application name")
    application_version: str = Field(
        default="current",
        description="Application version. If omitted, discoveryInput.applicationVersion is used when available, otherwise 'current'.",
    )
    skip_cache: bool = Field(
        False,
        description="Whether to skip already processed data from a different session when scraper input is the same.",
    )


class ScrapeRequest(StrictRequestModel, ScrapeJobInput):
    """
    Request body to start the scrape job.

    The ignored fields are excluded from dumps, so they change neither the stored job
    input nor its cache identity.
    """

    starter_links: List[HttpLink] = Field(..., description="Initial http or https URLs to scrape")

    trusted_domains: List[str] | None = Field(default=None, exclude=True, deprecated=True, description=_IGNORED)
    max_scraper_iterations: int | None = Field(default=None, exclude=True, deprecated=True, description=_IGNORED)
    run_parts: str | None = Field(default=None, exclude=True, deprecated=True, description=_IGNORED)
    scraper_url_select_method: str | None = Field(default=None, exclude=True, deprecated=True, description=_IGNORED)
    return_fulltext: bool | None = Field(default=None, exclude=True, deprecated=True, description=_IGNORED)


class ScrapeResult(CamelCaseModel):
    finish_reason: str
    saved_documentations_count: int
    saved_chunks_count: int
    saved_documentations: List[Documentation]


class ScrapeJobStatusResponse(JobStatusIterationResponse):
    """Status of a scrape job with the saved documentation when the job is finished."""

    result: Optional[ScrapeResult] = Field(default=None, description="Saved documentation when the job is finished.")


class RelevantLinks(BaseModel):
    """
    Schema for LLM output containing relevant links
    """

    links: List[str] = Field(description="List of links deemed relevant")
