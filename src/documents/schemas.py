# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import uuid
from typing import Any, List, Literal, Optional

from pydantic import AliasChoices, BaseModel, Field

from src.core.schema import CamelCaseModel


class RelevantDocumentationItem(CamelCaseModel):
    """Stored source chunk and its document metadata, suitable for read-only display."""

    doc_id: uuid.UUID
    chunk_id: uuid.UUID
    content: str
    source: Literal["scraper", "upload"]
    url: str | None = None
    filename: str | None = None
    content_type: str | None = None
    chunk_number: int | None = None


def normalize_count(value: Any) -> Any:
    """Normalize nullish LLM count outputs to zero before Pydantic integer parsing."""
    if value is None:
        return 0
    if isinstance(value, str) and value.strip().lower() in {"", "null", "none", "unknown", "n/a"}:
        return 0
    return value


class ReferenceItem(BaseModel):
    """
    Individual reference item extracted from documentation.
    """

    url: str = Field(description="The URL of the reference")
    description: str = Field(description="Description or context for the reference")
    number: int = Field(description="Unique number assigned to the reference for citation")


class DocumentationReferences(BaseModel):
    """
    References extracted from documentation using crawl4ai markdown generation.
    """

    documentation_url: str = Field(description="The URL of the documentation from which references were extracted")
    references: List[ReferenceItem] = Field(
        description="List of structured reference items with URL, description, and number"
    )
    references_markdown: str = Field(description="Markdown of references in the format from the crawl4ai generator")
    text_with_citations: str = Field(description="Markdown string containing in-text citations")


class DocumentationItem(CamelCaseModel):
    """Unified documentation item that can come from scraper or user upload."""

    chunk_id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        description="Unique identifier for this documentation chunk",
    )
    doc_id: Optional[uuid.UUID] = Field(
        None,
        description="Document identifier shared across chunks from the same source document",
    )
    source: str = Field(..., description="Source type: 'scraper' or 'upload'")
    scrape_job_ids: Optional[list[uuid.UUID]] = Field(
        None,
        description="List of scrape job IDs that created or needed this documentation item",
    )
    url: Optional[str] = Field(None, description="URL for scraped documentation, null for uploads")
    summary: Optional[str] = Field(None, description="Summary of the content")
    content: str = Field(..., description="The actual documentation text")
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        serialization_alias="@metadata",
        validation_alias=AliasChoices("@metadata", "metadata"),
        description=(
            "Additional metadata: chunk_number, num_endpoints, token_count, character_count, content_type, tags, "
            "category. Serialized as '@metadata'"
        ),
    )


class SavedDocumentation(CamelCaseModel):
    """
    Scraped or uploaded documentation prepared for chunk processing.
    """

    url: str
    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    content_type: Optional[str] = None
    content: Optional[str] = None
