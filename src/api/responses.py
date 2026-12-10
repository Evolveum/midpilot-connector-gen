# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import logging
from typing import Any, Optional, TypeVar
from uuid import UUID

from pydantic import BaseModel, Field

from src.core.schema import StrictResponseModel
from src.jobs import get_job_status
from src.jobs.schema import BaseJobStatusResponse, BaseProgress
from src.shared.enums import JobStatus

logger = logging.getLogger(__name__)

StatusResponseT = TypeVar("StatusResponseT", bound=BaseJobStatusResponse)

CORRUPTED_RESULT_ERROR = "Corrupted result payload"


class HealthResponse(StrictResponseModel):
    message: str = Field(..., description="Always 'OK' while the service runs.")


class MessageResponse(StrictResponseModel):
    """Confirmation of a change in a session."""

    message: str = Field(..., description="What was changed.")
    session_id: UUID = Field(..., description="Session ID.")


class ObjectClassMessageResponse(MessageResponse):
    """Confirmation of a change of one object class."""

    object_class: str = Field(..., description="Normalized name of the object class.")


class RelationMessageResponse(MessageResponse):
    """Confirmation of a change of one relation."""

    relation_name: str = Field(..., description="Name of the relation.")


def _read_finished_result(status: dict[str, Any], model_cls: type[BaseModel]) -> tuple[Optional[BaseModel], bool]:
    """Read the stored result of a finished job through its model.

    Returns the result and whether the stored payload does not match the model. Only a
    finished job has a result.
    """
    stored = status.get("result")
    if status.get("status") != JobStatus.finished.value or not isinstance(stored, dict):
        return None, False
    try:
        if "result" in stored and isinstance(stored["result"], dict):
            actual_result = dict(stored["result"])
        else:
            actual_result = dict(stored)

        # Some payloads may omit this optional list; normalize for robust model validation.
        if isinstance(actual_result.get("objectClasses"), list):
            for obj_class in actual_result["objectClasses"]:
                if isinstance(obj_class, dict):
                    relevant = obj_class.get("relevantDocumentations")
                    if not isinstance(relevant, list):
                        obj_class["relevantDocumentations"] = []

        return model_cls.model_validate(actual_result), False
    except Exception:
        # The validation error belongs in the log, not the response.
        logger.exception("[Api:JobStatus] Stored job result does not match %s", model_cls.__name__)
        return None, True


def _status_response(
    response_cls: type[StatusResponseT],
    job_id: UUID | None,
    status: dict[str, Any],
    model_cls: type[BaseModel],
    progress: Any,
) -> StatusResponseT:
    result, corrupted = _read_finished_result(status, model_cls)
    fields = {
        "jobId": status.get("jobId", job_id),
        "status": JobStatus.failed if corrupted else JobStatus(status.get("status", JobStatus.not_found.value)),
        "createdAt": status.get("createdAt"),
        "startedAt": status.get("startedAt"),
        "updatedAt": status.get("updatedAt"),
        "progress": progress,
        "result": result,
        "errors": [CORRUPTED_RESULT_ERROR] if corrupted else status.get("errors"),
    }
    # Only fields with a value are set. Routes that leave out empty fields use
    # ``response_model_exclude_unset``: unlike ``exclude_none`` it keeps the nulls the stored
    # result has, such as ``"format": null`` of empty generated code.
    return response_cls(**{name: value for name, value in fields.items() if value is not None})


async def build_stage_status_response(
    job_id: UUID | None,
    model_cls: type[BaseModel],
    response_cls: type[StatusResponseT],
) -> StatusResponseT:
    """Build a status response with stage-only progress and the result read through ``model_cls``."""
    status = await get_job_status(job_id)
    prog = status.get("progress") or {}
    progress: Optional[BaseProgress] = None
    if isinstance(prog, dict) and ("stage" in prog or "message" in prog):
        progress = BaseProgress(**{key: prog[key] for key in ("stage", "message") if prog.get(key) is not None})
    return _status_response(response_cls, job_id, status, model_cls, progress)


async def build_typed_job_status_response(
    job_id: UUID | None,
    model_cls: type[BaseModel],
    response_cls: type[StatusResponseT],
) -> StatusResponseT:
    """Build a status response with counter progress and the result read through ``model_cls``.

    A finished job whose stored result does not match the model is reported as failed with
    a generic error, so the response never carries a payload that breaks its schema.
    """
    status = await get_job_status(job_id)
    return _status_response(response_cls, job_id, status, model_cls, status.get("progress"))
