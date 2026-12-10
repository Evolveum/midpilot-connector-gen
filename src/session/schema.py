# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, Literal, Optional
from uuid import UUID

from pydantic import AliasChoices, BaseModel, Field

from src.core.schema import CamelCaseModel, StrictRequestModel, StrictResponseModel
from src.shared.enums import JobStatus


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


class SessionSummaryResponse(StrictResponseModel):
    session_id: UUID = Field(..., description="Session ID")
    created_at: str = Field(..., description="Creation time (ISO 8601)")
    updated_at: str = Field(..., description="Last change time (ISO 8601)")
    message: str = Field(..., description="Confirmation message")


class JobSummary(StrictResponseModel):
    """One job of a session. Optional keys are present only when they have a value."""

    job_id: UUID = Field(..., description="Job ID")
    type: str = Field(..., description="Job type, e.g. 'digester.getObjectClass'")
    status: JobStatus = Field(..., description="Current status of the job")
    created_at: str = Field(..., description="Creation time (ISO 8601)")
    attempt_count: int = Field(..., ge=0, description="Number of started attempts")
    max_attempts: int = Field(..., ge=0, description="Maximum number of attempts")
    updated_at: Optional[str] = Field(default=None, description="Last update time (ISO 8601)")
    started_at: Optional[str] = Field(default=None, description="Start time (ISO 8601)")
    finished_at: Optional[str] = Field(default=None, description="End time (ISO 8601)")
    worker_id: Optional[str] = Field(default=None, description="Worker running the job, set only while it runs")
    claim_expires_at: Optional[str] = Field(
        default=None, description="Time the worker claim expires (ISO 8601), set only while the job runs"
    )


class SessionJobsResponse(StrictResponseModel):
    session_id: UUID = Field(..., description="Session ID")
    jobs: list[JobSummary] = Field(..., description="All jobs of the session, oldest first")


class DocumentationUploadStatusResponse(StrictResponseModel):
    session_id: UUID = Field(..., description="Session ID")
    upload_jobs: list[JobSummary] = Field(..., description="Documentation upload jobs of the session")
    total_uploads: int = Field(..., ge=0, description="Number of upload jobs")


class DocumentationUploadResponse(StrictResponseModel):
    message: str = Field(..., description="Confirmation message")
    session_id: UUID = Field(..., description="Session ID")
    job_id: UUID = Field(..., description="ID of the job that processes the upload")
    doc_id: UUID = Field(..., description="Document ID")
    status: Literal["queued"] = Field(..., description="Status of the new job")


class DocumentationImportResponse(StrictResponseModel):
    message: str = Field(..., description="Confirmation message")
    session_id: UUID = Field(..., description="Session ID")
    doc_id: UUID = Field(..., description="Document ID")
    imported_chunks: int = Field(..., ge=0, description="Number of imported chunks")


class DocumentationDeleteResponse(StrictResponseModel):
    message: str = Field(..., description="Confirmation message")
    session_id: UUID = Field(..., description="Session ID")
    deleted_doc_id: UUID = Field(..., description="ID of the deleted document")
    deleted_chunks: int = Field(..., ge=0, description="Number of deleted chunks")
