# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import logging
from typing import Optional
from uuid import UUID

from pydantic import BaseModel

from src.jobs import get_job_status
from src.jobs.schema import BaseProgress, JobStatusMultiDocResponse, JobStatusStageResponse
from src.shared.enums import JobStatus

logger = logging.getLogger(__name__)


async def build_stage_status_response(job_id: UUID | None) -> JobStatusStageResponse:
    """Build a stage-only status response (stage + message)."""
    status = await get_job_status(job_id)
    raw_status = status.get("status", JobStatus.not_found.value)
    enum_status = JobStatus(raw_status)
    prog = status.get("progress") or {}
    progress: Optional[BaseProgress] = None
    if isinstance(prog, dict) and ("stage" in prog or "message" in prog):
        progress = BaseProgress(stage=prog.get("stage"), message=prog.get("message"))

    return JobStatusStageResponse(
        jobId=status.get("jobId", job_id),
        status=enum_status,
        createdAt=status.get("createdAt"),
        startedAt=status.get("startedAt"),
        updatedAt=status.get("updatedAt"),
        progress=progress,
        result=status.get("result"),
        errors=status.get("errors"),
    )


async def build_multi_doc_status_response(job_id: UUID | None) -> JobStatusMultiDocResponse:
    """
    Build a typed job status response with document progress counters.

    Progress is validated against MultiDocProgress, retaining stage, message,
    processedDocuments, and totalDocuments. Unknown progress fields are ignored.
    """
    status = await get_job_status(job_id)
    raw_status = status.get("status", JobStatus.not_found.value)
    enum_status = JobStatus(raw_status)

    return JobStatusMultiDocResponse(
        jobId=status.get("jobId", job_id),
        status=enum_status,
        createdAt=status.get("createdAt"),
        startedAt=status.get("startedAt"),
        updatedAt=status.get("updatedAt"),
        progress=status.get("progress"),
        result=status.get("result"),
        errors=status.get("errors"),
    )


async def build_typed_job_status_response(job_id: UUID, model_cls: type[BaseModel]) -> JobStatusMultiDocResponse:
    """Build multi-doc status response and parse successful result into the provided model class."""
    status = await get_job_status(job_id)
    raw_status = status.get("status", JobStatus.not_found.value)
    result_payload = None

    if raw_status == JobStatus.finished.value and isinstance(status.get("result"), dict):
        try:
            result_dict = status["result"]
            if "result" in result_dict and isinstance(result_dict["result"], dict):
                actual_result = dict(result_dict["result"])
            else:
                actual_result = dict(result_dict)

            # Some payloads may omit this optional list; normalize for robust model validation.
            if isinstance(actual_result.get("objectClasses"), list):
                for obj_class in actual_result["objectClasses"]:
                    if isinstance(obj_class, dict):
                        relevant = obj_class.get("relevantDocumentations")
                        if not isinstance(relevant, list):
                            obj_class["relevantDocumentations"] = []

            result_payload = model_cls.model_validate(actual_result)
        except Exception:
            # The validation error quotes the stored values; it belongs in the log, not the response.
            logger.exception("[Api:JobStatus] Stored job result does not match %s", model_cls.__name__)
            return JobStatusMultiDocResponse(
                jobId=status.get("jobId", job_id),
                status=JobStatus.failed,
                createdAt=status.get("createdAt"),
                startedAt=status.get("startedAt"),
                updatedAt=status.get("updatedAt"),
                progress=status.get("progress"),
                errors=["Corrupted result payload"],
            )

    enum_status = JobStatus(raw_status)
    return JobStatusMultiDocResponse(
        jobId=status.get("jobId", job_id),
        status=enum_status,
        createdAt=status.get("createdAt"),
        startedAt=status.get("startedAt"),
        updatedAt=status.get("updatedAt"),
        progress=status.get("progress"),
        result=result_payload,
        errors=status.get("errors"),
    )
