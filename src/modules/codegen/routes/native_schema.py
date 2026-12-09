# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Codegen native-schema endpoints."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.request_validation import entity_name_path
from src.api.responses import ObjectClassMessageResponse, build_stage_status_response
from src.core.db import DbSession
from src.database.repositories.session_repository import SessionRepository
from src.documents.normalize import normalize_object_class_name
from src.jobs.schema import JobCreateResponse
from src.modules.codegen.enums import ArtifactKind, build_object_class_operation_key
from src.modules.codegen.orchestration import schedule_native_schema_job
from src.modules.codegen.persistence import store_object_class_output_override
from src.modules.codegen.routes.dependencies import validated_connector_code
from src.modules.codegen.schema import (
    ConnectorCode,
    GroovyCodePayload,
    NativeSchemaCodegenInput,
    NativeSchemaJobStatusResponse,
)
from src.session.access import ensure_session_exists, resolve_session_job_id
from src.shared.enums import ApiType
from src.shared.session_keys import codegen_operation_keys

router = APIRouter(tags=["Codegen: Native Schema"])


@router.post(
    "/{session_id}/classes/{object_class}/native-schema",
    response_model=JobCreateResponse,
    summary="Generate native schema for object class",
)
async def generate_native_schema(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    skip_cache: bool = Query(False, alias="skipCache", description="Whether to skip cached data for generation"),
    api_type: Optional[ApiType] = Query(
        None,
        alias="apiType",
        description="Override the API protocol (REST/SCIM/SQL); falls back to the detected apiType when omitted.",
    ),
    db: AsyncSession = DbSession,
    codegen_input: Optional[NativeSchemaCodegenInput] = None,
):
    """
    Generate native Groovy schema from attributes.
    Loads attributes from session automatically.
    """
    # midPoint's spelling goes into the generated artifact; session keys normalize it.
    object_class = object_class.strip()
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    job_id = await schedule_native_schema_job(
        repo=repo,
        session_id=session_id,
        object_class=object_class,
        api_type=api_type,
        skip_cache=skip_cache,
        codegen_input=codegen_input,
    )

    return JobCreateResponse(jobId=job_id)


@router.get(
    "/{session_id}/classes/{object_class}/native-schema",
    response_model=NativeSchemaJobStatusResponse,
    summary="Get native schema generation status",
    response_model_exclude_unset=True,
)
async def get_native_schema_status(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    jobId: Optional[UUID] = Query(None, description="Job ID (optional)"),
    db: AsyncSession = DbSession,
):
    """
    Get the status of native schema generation job.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    jobId = await resolve_session_job_id(
        repo,
        session_id,
        jobId,
        session_key=codegen_operation_keys(
            build_object_class_operation_key(object_class, ArtifactKind.NATIVE_SCHEMA)
        ).job_id,
        job_label="native schema",
        not_found_detail=f"No native schema job found for {object_class} in session {session_id}",
    )

    return await build_stage_status_response(jobId, ConnectorCode, NativeSchemaJobStatusResponse)


@router.put(
    "/{session_id}/classes/{object_class}/native-schema",
    response_model=ObjectClassMessageResponse,
    summary="Override native schema",
)
async def override_native_schema(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    native_schema: GroovyCodePayload = Depends(validated_connector_code),
    db: AsyncSession = DbSession,
):
    """
    Manually override the native schema for an object class.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)
    await store_object_class_output_override(repo, session_id, object_class, ArtifactKind.NATIVE_SCHEMA, native_schema)

    return {
        "message": f"Native schema for {object_class} overridden successfully",
        "sessionId": session_id,
        "objectClass": object_class,
    }
