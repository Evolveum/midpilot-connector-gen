# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Codegen create/update/delete endpoints (they share the per-object-class operation flow)."""

from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.ext.asyncio import AsyncSession

from src.api.request_validation import entity_name_path
from src.api.responses import ObjectClassMessageResponse, build_typed_job_status_response
from src.core.db import DbSession
from src.database.repositories.session_repository import SessionRepository
from src.documents.normalize import normalize_object_class_name
from src.jobs.schema import JobCreateResponse
from src.modules.codegen import generation
from src.modules.codegen.enums import ArtifactKind, build_object_class_operation_key
from src.modules.codegen.orchestration import schedule_operation_job
from src.modules.codegen.persistence import store_object_class_output_override
from src.modules.codegen.routes.dependencies import validated_connector_code
from src.modules.codegen.schema import (
    CodegenOperationInput,
    ConnectorCode,
    ConnectorCodeJobStatusResponse,
    GroovyCodePayload,
)
from src.session.access import ensure_session_exists, resolve_session_job_id
from src.shared.enums import ApiType
from src.shared.job_types import JobType
from src.shared.session_keys import codegen_operation_keys

router = APIRouter()


# Codegen Operations - Create
@router.post(
    "/{session_id}/classes/{object_class}/create",
    tags=["Codegen: Create"],
    response_model=JobCreateResponse,
    summary="Generate create code for object class",
)
async def generate_create(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    skip_cache: bool = Query(False, alias="skipCache", description="Whether to skip cached data for generation"),
    api_type: Optional[ApiType] = Query(
        None,
        alias="apiType",
        description="Override the API protocol (REST/SCIM/SQL); falls back to the detected apiType when omitted.",
    ),
    db: AsyncSession = DbSession,
    codegen_input: Optional[CodegenOperationInput] = None,
):
    """
    Generate Groovy create code for the given object class.
    Loads attributes and endpoints from session automatically.
    """
    # midPoint's spelling goes into the generated artifact; session keys normalize it.
    object_class = object_class.strip()
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    job_id = await schedule_operation_job(
        repo=repo,
        session_id=session_id,
        object_class=object_class,
        skip_cache=skip_cache,
        api_type=api_type,
        codegen_input=codegen_input,
        keys=codegen_operation_keys(build_object_class_operation_key(object_class, ArtifactKind.CREATE)),
        job_type=JobType.CODEGEN_CREATE,
        worker=generation.generate_create_code,
    )

    return JobCreateResponse(jobId=job_id)


@router.get(
    "/{session_id}/classes/{object_class}/create",
    tags=["Codegen: Create"],
    response_model=ConnectorCodeJobStatusResponse,
    summary="Get create generation status",
)
async def get_create_status(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    jobId: Optional[UUID] = Query(None, description="Job ID (optional)"),
    db: AsyncSession = DbSession,
):
    """
    Get the status of create code generation job.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    jobId = await resolve_session_job_id(
        repo,
        session_id,
        jobId,
        session_key=codegen_operation_keys(build_object_class_operation_key(object_class, ArtifactKind.CREATE)).job_id,
        job_label="create",
        not_found_detail=f"No create job found for {object_class} in session {session_id}",
    )

    return await build_typed_job_status_response(jobId, ConnectorCode, ConnectorCodeJobStatusResponse)


@router.put(
    "/{session_id}/classes/{object_class}/create",
    response_model=ObjectClassMessageResponse,
    tags=["Codegen: Create"],
    summary="Override create code",
)
async def override_create(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    create_code: GroovyCodePayload = Depends(validated_connector_code),
    db: AsyncSession = DbSession,
):
    """
    Manually override the create code for an object class.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)
    await store_object_class_output_override(repo, session_id, object_class, ArtifactKind.CREATE, create_code)

    return {
        "message": f"Create code for {object_class} overridden successfully",
        "sessionId": session_id,
        "objectClass": object_class,
    }


# Codegen Operations - Update
@router.post(
    "/{session_id}/classes/{object_class}/update",
    tags=["Codegen: Update"],
    response_model=JobCreateResponse,
    summary="Generate update code for object class",
)
async def generate_update(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    skip_cache: bool = Query(False, alias="skipCache", description="Whether to skip cached data for generation"),
    api_type: Optional[ApiType] = Query(
        None,
        alias="apiType",
        description="Override the API protocol (REST/SCIM/SQL); falls back to the detected apiType when omitted.",
    ),
    db: AsyncSession = DbSession,
    codegen_input: Optional[CodegenOperationInput] = None,
):
    """
    Generate Groovy update code for the given object class.
    Loads attributes and endpoints from session automatically.
    """
    # midPoint's spelling goes into the generated artifact; session keys normalize it.
    object_class = object_class.strip()
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    job_id = await schedule_operation_job(
        repo=repo,
        session_id=session_id,
        object_class=object_class,
        skip_cache=skip_cache,
        api_type=api_type,
        codegen_input=codegen_input,
        keys=codegen_operation_keys(build_object_class_operation_key(object_class, ArtifactKind.UPDATE)),
        job_type=JobType.CODEGEN_UPDATE,
        worker=generation.generate_update_code,
    )

    return JobCreateResponse(jobId=job_id)


@router.get(
    "/{session_id}/classes/{object_class}/update",
    tags=["Codegen: Update"],
    response_model=ConnectorCodeJobStatusResponse,
    summary="Get update generation status",
)
async def get_update_status(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    jobId: Optional[UUID] = Query(None, description="Job ID (optional)"),
    db: AsyncSession = DbSession,
):
    """
    Get the status of update code generation job.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    jobId = await resolve_session_job_id(
        repo,
        session_id,
        jobId,
        session_key=codegen_operation_keys(build_object_class_operation_key(object_class, ArtifactKind.UPDATE)).job_id,
        job_label="update",
        not_found_detail=f"No update job found for {object_class} in session {session_id}",
    )

    return await build_typed_job_status_response(jobId, ConnectorCode, ConnectorCodeJobStatusResponse)


@router.put(
    "/{session_id}/classes/{object_class}/update",
    response_model=ObjectClassMessageResponse,
    tags=["Codegen: Update"],
    summary="Override update code",
)
async def override_update(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    update_code: GroovyCodePayload = Depends(validated_connector_code),
    db: AsyncSession = DbSession,
):
    """
    Manually override the update code for an object class.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)
    await store_object_class_output_override(repo, session_id, object_class, ArtifactKind.UPDATE, update_code)

    return {
        "message": f"Update code for {object_class} overridden successfully",
        "sessionId": session_id,
        "objectClass": object_class,
    }


# Codegen Operations - Delete
@router.post(
    "/{session_id}/classes/{object_class}/delete",
    tags=["Codegen: Delete"],
    response_model=JobCreateResponse,
    summary="Generate delete code for object class",
)
async def generate_delete(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    skip_cache: bool = Query(False, alias="skipCache", description="Whether to skip cached data for generation"),
    api_type: Optional[ApiType] = Query(
        None,
        alias="apiType",
        description="Override the API protocol (REST/SCIM/SQL); falls back to the detected apiType when omitted.",
    ),
    db: AsyncSession = DbSession,
    codegen_input: Optional[CodegenOperationInput] = None,
):
    """
    Generate Groovy delete code for the given object class.
    Loads attributes and endpoints from session automatically.
    """
    # midPoint's spelling goes into the generated artifact; session keys normalize it.
    object_class = object_class.strip()
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    job_id = await schedule_operation_job(
        repo=repo,
        session_id=session_id,
        object_class=object_class,
        skip_cache=skip_cache,
        api_type=api_type,
        codegen_input=codegen_input,
        keys=codegen_operation_keys(build_object_class_operation_key(object_class, ArtifactKind.DELETE)),
        job_type=JobType.CODEGEN_DELETE,
        worker=generation.generate_delete_code,
    )

    return JobCreateResponse(jobId=job_id)


@router.get(
    "/{session_id}/classes/{object_class}/delete",
    tags=["Codegen: Delete"],
    response_model=ConnectorCodeJobStatusResponse,
    summary="Get delete generation status",
)
async def get_delete_status(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    jobId: Optional[UUID] = Query(None, description="Job ID (optional)"),
    db: AsyncSession = DbSession,
):
    """
    Get the status of delete code generation job.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)

    jobId = await resolve_session_job_id(
        repo,
        session_id,
        jobId,
        session_key=codegen_operation_keys(build_object_class_operation_key(object_class, ArtifactKind.DELETE)).job_id,
        job_label="delete",
        not_found_detail=f"No delete job found for {object_class} in session {session_id}",
    )

    return await build_typed_job_status_response(jobId, ConnectorCode, ConnectorCodeJobStatusResponse)


@router.put(
    "/{session_id}/classes/{object_class}/delete",
    response_model=ObjectClassMessageResponse,
    tags=["Codegen: Delete"],
    summary="Override delete code",
)
async def override_delete(
    session_id: UUID = Path(..., description="Session ID"),
    object_class: str = entity_name_path(description="Object class name"),
    delete_code: GroovyCodePayload = Depends(validated_connector_code),
    db: AsyncSession = DbSession,
):
    """
    Manually override the delete code for an object class.
    """
    object_class = normalize_object_class_name(object_class)
    repo = SessionRepository(db)
    await ensure_session_exists(repo, session_id)
    await store_object_class_output_override(repo, session_id, object_class, ArtifactKind.DELETE, delete_code)

    return {
        "message": f"Delete code for {object_class} overridden successfully",
        "sessionId": session_id,
        "objectClass": object_class,
    }
