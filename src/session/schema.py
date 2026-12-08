# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Literal, Optional
from uuid import UUID

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from src.core.schema import CamelCaseModel, StrictRequestModel


@dataclass(frozen=True)
class RawUploadedDocumentation:
    data: bytes
    filename: str
    content_type: str
    content_hash: str


@dataclass(frozen=True)
class UploadedDocumentation:
    text: str
    filename: str
    content_type: str
    metadata: Dict[str, Any]
    preserve_as_single_item: bool = False


@dataclass(frozen=True)
class SessionUploadContext:
    app: str
    app_version: str


@dataclass(frozen=True)
class PreparedDocumentationUpload:
    raw_upload: RawUploadedDocumentation
    context: SessionUploadContext


@dataclass(frozen=True)
class ProcessedDocumentationChunk:
    index: int
    text: str
    summary: str
    metadata: Dict[str, Any]


class DocumentationItem(CamelCaseModel):
    """Unified documentation item that can come from scraper or user upload."""

    chunk_id: UUID = Field(
        default_factory=uuid.uuid4,
        description="Unique identifier for this documentation chunk",
    )
    doc_id: Optional[UUID] = Field(
        None,
        description="Document identifier shared across chunks from the same source document",
    )
    source: str = Field(..., description="Source type: 'scraper' or 'upload'")
    scrape_job_ids: Optional[list[UUID]] = Field(
        None,
        description="List of scrape job IDs that created or needed this documentation item",
    )
    url: Optional[str] = Field(None, description="URL for scraped documentation, null for uploads")
    summary: Optional[str] = Field(None, description="Summary of the content")
    content: str = Field(..., description="The actual documentation text")
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        serialization_alias="@metadata",
        validation_alias=AliasChoices("@metadata", "metadata"),
        description=(
            "Additional metadata: chunk_number, num_endpoints, token_count, character_count, content_type, tags, "
            "category. Serialized as '@metadata'"
        ),
    )


class DocumentationChunk(CamelCaseModel):
    """API model for one documentation chunk payload."""

    chunk_id: UUID = Field(
        ...,
        description="Unique identifier for the documentation chunk",
    )
    source: str = Field(..., description="Source type: 'scraper' or 'upload'")
    url: Optional[str] = Field(None, description="Scraped URL or upload file URI")
    summary: Optional[str] = Field(None, description="Chunk summary")
    content: str = Field(..., description="Chunk full text")
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        serialization_alias="metadata",
        validation_alias=AliasChoices("metadata", "@metadata"),
        description="Chunk metadata; accepts the GUI-facing '@metadata' key on input",
    )
    created_at: str = Field(
        ...,
        description="Creation timestamp (ISO 8601)",
    )
    scrape_job_ids: list[str] = Field(
        default_factory=list,
        description="Job IDs used for caching/reference",
    )


class Documentation(CamelCaseModel):
    """API model for one logical document containing all its chunks."""

    model_config = ConfigDict(extra="allow")

    doc_id: Optional[UUID] = Field(
        None,
        description="Document identifier shared across chunks",
    )
    chunks: list[DocumentationChunk] = Field(default_factory=list, description="All chunks of the document")


class DocumentationChunkImport(StrictRequestModel):
    """One chunk of a document to import, in the shape of the documentation export."""

    chunk_id: UUID = Field(..., description="Unique identifier for the documentation chunk")
    source: Literal["scraper", "upload"] = Field(..., description="Source type")
    url: Optional[str] = Field(None, description="Scraped URL or upload file URI")
    summary: Optional[str] = Field(None, description="Chunk summary")
    content: str = Field(..., description="Chunk full text")
    metadata: Dict[str, Any] = Field(
        default_factory=dict,
        validation_alias=AliasChoices("metadata", "@metadata"),
        description="Chunk metadata; accepts the GUI-facing '@metadata' key too",
    )
    created_at: datetime = Field(..., description="Creation timestamp (ISO 8601)")
    scrape_job_ids: list[UUID] = Field(default_factory=list, description="Job IDs used for caching/reference")


class DocumentationImport(StrictRequestModel):
    """Request body to import one document with all its chunks."""

    doc_id: Optional[UUID] = Field(None, description="Document identifier. Must match the path when present.")
    chunks: list[DocumentationChunkImport] = Field(
        default_factory=list, description="All chunks of the document. At least one is required."
    )


class SessionCreateResponse(BaseModel):
    """Response model for session creation."""

    sessionId: UUID = Field(..., description="The unique identifier for the created session")
    message: str = Field(..., description="Confirmation message about the session creation")
