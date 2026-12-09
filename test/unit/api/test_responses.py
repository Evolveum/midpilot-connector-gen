# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from pydantic import BaseModel

from src.api.responses import build_stage_status_response, build_typed_job_status_response
from src.jobs.schema import JobStatusMultiDocResponse
from src.modules.codegen.schema import ConnectorCode, ConnectorCodeJobStatusResponse, NativeSchemaJobStatusResponse
from src.shared.enums import JobStatus


class ExampleResult(BaseModel):
    value: str


@pytest.mark.asyncio
async def test_build_typed_job_status_response_validates_with_the_declared_model():
    job_id = uuid4()
    status = {
        "jobId": job_id,
        "status": JobStatus.finished.value,
        "result": {"result": {"value": "generated"}},
    }

    with patch("src.api.responses.get_job_status", new_callable=AsyncMock, return_value=status):
        response = await build_typed_job_status_response(job_id, ExampleResult, JobStatusMultiDocResponse)

    assert response.status is JobStatus.finished
    assert response.result == ExampleResult(value="generated")


@pytest.mark.asyncio
async def test_build_typed_job_status_response_keeps_timestamps_for_a_corrupted_result():
    """A corrupted payload must be reported with the same fields as any other failure,
    so a caller cannot tell the two apart by which fields went missing."""
    job_id = uuid4()
    status = {
        "jobId": job_id,
        "status": JobStatus.finished.value,
        "createdAt": "2026-09-04T10:00:00Z",
        "startedAt": "2026-09-04T10:00:01Z",
        "updatedAt": "2026-09-04T10:00:09Z",
        "progress": {"stage": "finished", "message": "done"},
        "result": {"result": {"unexpected": "shape"}},
    }

    with patch("src.api.responses.get_job_status", new_callable=AsyncMock, return_value=status):
        response = await build_typed_job_status_response(job_id, ExampleResult, JobStatusMultiDocResponse)

    assert response.status is JobStatus.failed
    assert response.createdAt == status["createdAt"]
    assert response.startedAt == status["startedAt"]
    assert response.updatedAt == status["updatedAt"]
    assert response.progress is not None
    assert (response.progress.stage, response.progress.message) == ("finished", "done")
    # The validation error quotes stored values; only the fact of the corruption reaches the client.
    assert response.errors == ["Corrupted result payload"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stored", "status", "errors"),
    [
        ({"format": None, "code": ""}, JobStatus.finished, None),
        ({"format": "YAML", "code": "objectClasses: {}"}, JobStatus.finished, None),
        ({"format": "XML", "code": "<x/>"}, JobStatus.failed, ["Corrupted result payload"]),
        ({"format": "YAML"}, JobStatus.failed, ["Corrupted result payload"]),
    ],
    ids=["empty-code", "yaml", "unknown-format", "missing-code"],
)
async def test_stored_codegen_result_is_read_through_its_model(stored, status, errors):
    """Codegen results used to be returned as stored. Now one that breaks the schema is a failed job."""
    job_id = uuid4()
    job = {"jobId": job_id, "status": JobStatus.finished.value, "result": stored}

    with patch("src.api.responses.get_job_status", new_callable=AsyncMock, return_value=job):
        response = await build_typed_job_status_response(job_id, ConnectorCode, ConnectorCodeJobStatusResponse)

    assert response.status is status
    assert response.errors == errors
    assert (response.result is not None) is (errors is None)


@pytest.mark.asyncio
async def test_unfinished_job_has_no_result_and_stage_progress_needs_a_stage_or_message():
    job_id = uuid4()
    job = {
        "jobId": job_id,
        "status": JobStatus.running.value,
        "progress": {"processedDocuments": 1},
        "result": {"format": "YAML", "code": "x"},
    }

    with patch("src.api.responses.get_job_status", new_callable=AsyncMock, return_value=job):
        response = await build_stage_status_response(job_id, ConnectorCode, NativeSchemaJobStatusResponse)

    assert response.status is JobStatus.running
    assert response.result is None
    assert response.progress is None
