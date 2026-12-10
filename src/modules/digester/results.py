# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Request-path orchestration for digester session results.

This module owns the relevance plumbing that sits between HTTP handlers and the
session store: persisting manual overrides together with their relevant-chunk
evidence, hydrating finished job results with relevance for responses, and
composing the detailed view of a single object class.

Keeping this logic here (instead of in the router) keeps the HTTP layer thin -
routers only parse input, delegate here, and map domain errors to responses.
"""

import logging
from typing import Any, Awaitable, Callable, Dict
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from src.core.observability.logging import describe_validation_error
from src.database.repositories.relevant_chunk_repository import RelevantChunkRepository
from src.database.repositories.session_repository import SessionRepository
from src.documents.normalize import normalize_object_class_name
from src.documents.relevance import (
    extract_attribute_relevance_rows,
    extract_endpoint_relevance_rows,
    extract_object_class_relevance_rows,
    hydrate_attributes_with_relevance,
    hydrate_endpoints_with_relevance,
    hydrate_object_classes_with_relevance,
    load_object_class_relevance_map,
    strip_attributes_relevance,
    strip_endpoints_relevance,
    strip_object_class_relevance,
)
from src.jobs.schema import JobStatusMultiDocResponse
from src.modules.digester.entities.object_classes import resolve_object_class, upsert_object_class
from src.modules.digester.errors import InvalidObjectClassesOutputError
from src.modules.digester.schemas import (
    AttributeResponse,
    ConnectivityEndpointResponse,
    EndpointResponse,
    ObjectClassDetailResponse,
    ObjectClassesResponse,
)
from src.shared.enums import JobStatus
from src.shared.session_keys import (
    CONNECTIVITY_ENDPOINT,
    METADATA,
    OBJECT_CLASSES,
    RELATIONS,
    attributes_keys,
    endpoints_keys,
)

logger = logging.getLogger(__name__)


def attributes_result_key(object_class: str) -> str:
    return attributes_keys(normalize_object_class_name(object_class)).output


def endpoints_result_key(object_class: str) -> str:
    return endpoints_keys(normalize_object_class_name(object_class)).output


# Internal helpers
def _safe_exception_summary(exc: Exception) -> str:
    errors = getattr(exc, "errors", None)
    if callable(errors):
        try:
            return repr(errors(include_input=False))
        except TypeError:
            return type(exc).__name__
    return type(exc).__name__


def _log_status_result_fallback(
    session_id: UUID,
    result_key: str,
    response_model: type[Any],
    exc: Exception,
) -> None:
    logger.warning(
        "[Digester:Results] Failed to hydrate session result; keeping original job result. session_id=%s result_key=%s response_model=%s error=%s",
        session_id,
        result_key,
        response_model.__name__,
        _safe_exception_summary(exc),
    )


async def _store_result_with_relevance(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    result_key: str,
    stripped_payload: Dict[str, Any],
    relevance_rows: list[Dict[str, Any]],
) -> None:
    await repo.update_session(session_id, {result_key: stripped_payload})
    relevant_repo = RelevantChunkRepository(db)
    await relevant_repo.replace_relevant_chunks_for_result(
        session_id=session_id,
        result_key=result_key,
        chunks=relevance_rows,
    )


async def _refresh_finished_status_result(
    response: JobStatusMultiDocResponse,
    repo: SessionRepository,
    session_id: UUID,
    result_key: str,
    response_model: type[Any],
    hydrate_payload: Callable[[Any], Awaitable[Any]],
) -> JobStatusMultiDocResponse:
    if response.status != JobStatus.finished:
        return response

    session_output = await repo.get_session_data(session_id, result_key)
    if not session_output:
        return response

    try:
        hydrated_output = await hydrate_payload(session_output)
        response.result = response_model.model_validate(hydrated_output)
    except Exception as exc:
        _log_status_result_fallback(session_id, result_key, response_model, exc)

    return response


# Status hydration (GET handlers)
async def refresh_object_classes_status(
    db: AsyncSession,
    repo: SessionRepository,
    response: JobStatusMultiDocResponse,
    session_id: UUID,
) -> JobStatusMultiDocResponse:
    async def hydrate_payload(payload: Any) -> Any:
        return await hydrate_object_classes_with_relevance(db, session_id, payload)

    return await _refresh_finished_status_result(
        response,
        repo,
        session_id,
        OBJECT_CLASSES.output,
        ObjectClassesResponse,
        hydrate_payload,
    )


async def refresh_attributes_status(
    db: AsyncSession,
    repo: SessionRepository,
    response: JobStatusMultiDocResponse,
    session_id: UUID,
    object_class: str,
) -> JobStatusMultiDocResponse:
    result_key = attributes_result_key(object_class)

    async def hydrate_payload(payload: Any) -> Any:
        return await hydrate_attributes_with_relevance(db, session_id, result_key, payload)

    return await _refresh_finished_status_result(
        response,
        repo,
        session_id,
        result_key,
        AttributeResponse,
        hydrate_payload,
    )


async def refresh_endpoints_status(
    db: AsyncSession,
    repo: SessionRepository,
    response: JobStatusMultiDocResponse,
    session_id: UUID,
    object_class: str,
) -> JobStatusMultiDocResponse:
    result_key = endpoints_result_key(object_class)

    async def hydrate_payload(payload: Any) -> Any:
        return await hydrate_endpoints_with_relevance(db, session_id, result_key, payload)

    return await _refresh_finished_status_result(
        response,
        repo,
        session_id,
        result_key,
        EndpointResponse,
        hydrate_payload,
    )


async def refresh_connectivity_endpoint_status(
    db: AsyncSession,
    repo: SessionRepository,
    response: JobStatusMultiDocResponse,
    session_id: UUID,
) -> JobStatusMultiDocResponse:
    async def hydrate_payload(payload: Any) -> Any:
        return await hydrate_endpoints_with_relevance(db, session_id, CONNECTIVITY_ENDPOINT.output, payload)

    return await _refresh_finished_status_result(
        response,
        repo,
        session_id,
        CONNECTIVITY_ENDPOINT.output,
        ConnectivityEndpointResponse,
        hydrate_payload,
    )


# Override storage (PUT handlers)
async def store_object_classes(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    object_classes_data: Dict[str, Any],
) -> None:
    """Replace all object classes in the session, persisting relevance separately."""
    relevance_rows = extract_object_class_relevance_rows(object_classes_data)
    stripped_payload = strip_object_class_relevance(object_classes_data)
    await _store_result_with_relevance(db, repo, session_id, OBJECT_CLASSES.output, stripped_payload, relevance_rows)


async def upsert_object_class_in_session(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    object_class: str,
    object_class_data: Dict[str, Any],
) -> bool:
    """Insert or update a single object class. Returns True when an existing class was updated."""
    object_classes_output = await repo.get_session_data(session_id, OBJECT_CLASSES.output)
    object_classes_output, updated = upsert_object_class(object_classes_output, object_class, object_class_data)
    relevance_rows = extract_object_class_relevance_rows(object_classes_output)
    stripped_payload = strip_object_class_relevance(object_classes_output)
    await _store_result_with_relevance(db, repo, session_id, OBJECT_CLASSES.output, stripped_payload, relevance_rows)
    return updated


async def store_attributes_override(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    object_class: str,
    attributes: Dict[str, Any],
) -> None:
    result_key = attributes_result_key(object_class)
    stripped_attributes = strip_attributes_relevance(attributes)
    existing_output = await repo.get_session_data(session_id, result_key)
    contexts: Dict[str, Dict[str, Any]] = {}
    for context_key in ("scimContext", "sqlContext"):
        existing_context = existing_output.get(context_key) if isinstance(existing_output, dict) else None
        incoming_context = attributes.get(context_key)
        context = incoming_context if isinstance(incoming_context, dict) else existing_context
        stripped_attributes.pop(context_key, None)
        if isinstance(context, dict):
            contexts[context_key] = context

    if contexts:
        if isinstance(stripped_attributes.get("attributes"), dict):
            stripped_attributes.update(contexts)
        else:
            stripped_attributes = {"attributes": stripped_attributes, **contexts}
    relevance_rows = extract_attribute_relevance_rows(attributes, result_key)
    await _store_result_with_relevance(db, repo, session_id, result_key, stripped_attributes, relevance_rows)


async def store_endpoints_override(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    object_class: str,
    endpoints: Dict[str, Any],
) -> None:
    result_key = endpoints_result_key(object_class)
    stripped_endpoints = strip_endpoints_relevance(endpoints)
    relevance_rows = extract_endpoint_relevance_rows(endpoints, result_key)
    await _store_result_with_relevance(db, repo, session_id, result_key, stripped_endpoints, relevance_rows)


async def store_connectivity_endpoint_override(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    payload: Dict[str, Any],
) -> None:
    stripped_payload = strip_endpoints_relevance(payload)
    relevance_rows = extract_endpoint_relevance_rows(payload, CONNECTIVITY_ENDPOINT.output)
    await _store_result_with_relevance(
        db, repo, session_id, CONNECTIVITY_ENDPOINT.output, stripped_payload, relevance_rows
    )


async def store_relations_override(
    repo: SessionRepository,
    session_id: UUID,
    payload: Dict[str, Any],
) -> None:
    await repo.update_session(session_id, {RELATIONS.output: payload})


async def store_metadata_output(
    repo: SessionRepository,
    session_id: UUID,
    payload: Dict[str, Any],
) -> None:
    await repo.update_session(session_id, {METADATA.output: payload})


def _select_attributes_payload(hydrated_attributes: Dict[str, Any]) -> Dict[str, Any]:
    """Pick the attribute map from a hydrated attributes payload.

    Two legitimate shapes reach this point:
    - the wrapped shape ``{"attributes": {...}, "relevantDocumentations": [...]}``
      produced by the extraction pipeline, and
    - the direct attribute map ``{attr_name: {...}}`` produced by a PUT override.

    A wrapped payload whose ``attributes`` field is malformed (present but not a
    dict) yields ``{}`` rather than leaking wrapper keys (e.g. ``relevantDocumentations``)
    into the attribute map.
    """
    attributes = hydrated_attributes.get("attributes")
    if isinstance(attributes, dict):
        return attributes
    if "attributes" in hydrated_attributes:
        return {}
    # The contexts are returned next to the attributes, not as attributes.
    return {key: value for key, value in hydrated_attributes.items() if key not in ("scimContext", "sqlContext")}


async def build_object_class_detail(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    object_class: str,
) -> Dict[str, Any]:
    """Assemble a single object class enriched with relevance, attributes and endpoints.

    Uses the shared class lookup contract (404 for missing classes, 422 for
    an invalid objectClasses collection).
    """
    target_object_class = await resolve_object_class(repo, session_id, object_class)

    result = target_object_class.copy()
    normalized_name = normalize_object_class_name(object_class)

    try:
        relevance_map = await load_object_class_relevance_map(db, session_id)
        result["relevantDocumentations"] = relevance_map.get(normalized_name, [])
    except Exception as exc:
        logger.warning(
            "[Digester:Results] Failed to load object class relevance map; using stored relevance. session_id=%s object_class=%s error=%s",
            session_id,
            object_class,
            _safe_exception_summary(exc),
        )
        result["relevantDocumentations"] = result.get("relevantDocumentations", [])

    attributes_output = await repo.get_session_data(session_id, attributes_keys(normalized_name).output)
    if attributes_output and isinstance(attributes_output, dict):
        hydrated_attributes = await hydrate_attributes_with_relevance(
            db,
            session_id,
            attributes_keys(normalized_name).output,
            attributes_output,
        )
        result["attributes"] = _select_attributes_payload(hydrated_attributes)
        scim_context = hydrated_attributes.get("scimContext")
        if isinstance(scim_context, dict):
            result["scimContext"] = scim_context
        sql_context = hydrated_attributes.get("sqlContext")
        if isinstance(sql_context, dict):
            result["sqlContext"] = sql_context

    endpoints_output = await repo.get_session_data(session_id, endpoints_keys(normalized_name).output)
    if endpoints_output and isinstance(endpoints_output, dict):
        hydrated_endpoints = await hydrate_endpoints_with_relevance(
            db,
            session_id,
            endpoints_keys(normalized_name).output,
            endpoints_output,
        )
        if isinstance(hydrated_endpoints.get("endpoints"), list):
            result["endpoints"] = hydrated_endpoints.get("endpoints", [])
        else:
            result["endpoints"] = []

    return result


async def read_object_class_detail(
    db: AsyncSession,
    repo: SessionRepository,
    session_id: UUID,
    object_class: str,
) -> ObjectClassDetailResponse:
    """Return the object class detail in its response schema.

    A ``PUT`` before 1.1.0 stored any JSON. Keys the schema does not know are left out. A value
    the schema does not allow is reported like any other stored class data that breaks the contract.
    """
    detail = await build_object_class_detail(db, repo, session_id, object_class)
    try:
        return ObjectClassDetailResponse.model_validate(detail, extra="ignore")
    except ValidationError as exc:
        logger.warning(
            "[Digester:Results] Stored object class does not match its schema: %s", describe_validation_error(exc)
        )
        raise InvalidObjectClassesOutputError(session_id) from exc
