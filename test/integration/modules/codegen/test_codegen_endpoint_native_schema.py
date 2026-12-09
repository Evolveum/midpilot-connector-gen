# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Integration tests for codegen native-schema endpoints."""

from unittest.mock import ANY, AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.jobs import job_input_reference
from src.modules.codegen.routes.native_schema import (
    generate_native_schema,
    get_native_schema_status,
    override_native_schema,
)
from src.modules.codegen.schema import (
    CodegenRepairContext,
    ConnectorCode,
    GroovyCodePayload,
    NativeSchemaJobStatusResponse,
)
from src.modules.digester.errors import AttributesNotFoundError
from src.shared.enums import ApiType, JobStatus


# NATIVE SCHEMA
@pytest.mark.asyncio
async def test_generate_native_schema_success():
    """Test successful generation of native schema."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.get_session_data = AsyncMock(return_value={"username": {"type": "string"}})
    mock_repo.update_session = AsyncMock()

    with (
        patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=mock_repo),
        patch("src.modules.codegen.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
        patch(
            "src.modules.codegen.orchestration.resolve_effective_api_type",
            new_callable=AsyncMock,
            return_value=ApiType.REST,
        ),
    ):
        job_id = uuid4()
        session_id = uuid4()
        mock_schedule.return_value = job_id

        response = await generate_native_schema(
            session_id,
            "User",
            skip_cache=True,
            db=MagicMock(),
        )

        assert response.jobId == job_id
        mock_repo.session_exists.assert_awaited_once_with(session_id)
        # Session keys are normalized; the worker keeps the spelling midPoint requested.
        mock_repo.get_session_data.assert_awaited_once_with(session_id, "userAttributesOutput")
        mock_schedule.assert_awaited_once_with(
            db=mock_repo.db,
            job_type="codegen.getNativeSchema",
            input_payload={
                "attributes": {"username": {"type": "string"}},
                "objectClass": "User",
                "skipCache": True,
                "apiType": "rest",
            },
            worker=ANY,
            worker_args=(job_input_reference("attributes"), "User"),
            worker_kwargs={"session_id": session_id, "protocol": ApiType.REST},
            initial_stage="queue",
            initial_message="Queued code generation",
            session_id=session_id,
            session_result_key="userNativeSchemaOutput",
        )
        mock_repo.update_session.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_native_schema_uses_repair_context_only():
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.get_session_data = AsyncMock(return_value={"username": {"type": "string"}})
    mock_repo.update_session = AsyncMock()

    with (
        patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=mock_repo),
        patch("src.modules.codegen.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
        patch(
            "src.modules.codegen.orchestration.resolve_effective_api_type",
            new_callable=AsyncMock,
            return_value=ApiType.REST,
        ),
    ):
        job_id = uuid4()
        session_id = uuid4()
        mock_schedule.return_value = job_id

        response = await generate_native_schema(
            session_id,
            "User",
            db=MagicMock(),
            codegen_input=CodegenRepairContext.model_validate(
                {
                    "currentScript": 'objectClass("User") {',
                    "midpointErrors": ["Missing method: request.pathParameter(...)"],
                    "preferredEndpoints": [{"method": "GET", "path": "/users"}],
                }
            ),
        )

    assert response.jobId == job_id
    _, schedule_kwargs = mock_schedule.call_args
    assert "preferredEndpoints" not in schedule_kwargs["input_payload"]
    assert schedule_kwargs["input_payload"]["currentScript"].startswith('objectClass("User")')
    assert schedule_kwargs["worker_kwargs"]["repair_context"].midpoint_errors == [
        "Missing method: request.pathParameter(...)"
    ]

    update_args = mock_repo.update_session.call_args[0]
    inputs = update_args[1]["userNativeSchemaInput"]
    assert "preferredEndpoints" not in inputs
    assert "attributes" not in inputs
    assert inputs["objectClass"] == "User"
    assert inputs["midpointErrors"] == ["Missing method: request.pathParameter(...)"]


@pytest.mark.asyncio
async def test_get_native_schema_status_found():
    """Test getting native schema generation status when job exists."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_job_repo = MagicMock()
    mock_job_repo.get_job_for_session = AsyncMock(return_value=MagicMock())

    fake_status = MagicMock(
        jobId=ANY,
        status=JobStatus.finished,
        result={"format": "GROOVY", "code": "mocked groovy code"},
        progress={"stage": "queued"},
        errors=None,
    )

    with (
        patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=mock_repo),
        patch("src.session.access.JobRepository", return_value=mock_job_repo),
        patch(
            "src.modules.codegen.routes.native_schema.build_stage_status_response",
            new_callable=AsyncMock,
            return_value=fake_status,
        ) as mock_builder,
    ):
        job_id = uuid4()
        session_id = uuid4()

        response = await get_native_schema_status(session_id, "User", job_id, db=MagicMock())

        assert response.status == JobStatus.finished
        assert response.result == {"format": "GROOVY", "code": "mocked groovy code"}
        mock_repo.session_exists.assert_awaited_once_with(session_id)
        mock_job_repo.get_job_for_session.assert_awaited_once_with(job_id, session_id)
        mock_builder.assert_awaited_once_with(job_id, ConnectorCode, NativeSchemaJobStatusResponse)


@pytest.mark.asyncio
async def test_override_native_schema_success():
    """Test manual override of native schema."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.update_session = AsyncMock()

    with patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=mock_repo):
        session_id = uuid4()
        response = await override_native_schema(
            session_id,
            "User",
            GroovyCodePayload(code='objectClass("User") {}'),
            db=MagicMock(),
        )

        assert response["message"] == "Native schema for user overridden successfully"
        assert response["sessionId"] == session_id
        assert response["objectClass"] == "user"
        mock_repo.update_session.assert_awaited_once_with(
            session_id,
            {"userNativeSchemaOutput": {"format": "GROOVY", "code": 'objectClass("User") {}'}},
        )


# ERROR HANDLING
@pytest.mark.asyncio
async def test_generate_native_schema_missing_class():
    """If attributes for the class don't exist in session, raise 404."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.get_session_data = AsyncMock(return_value=None)

    with patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=mock_repo):
        with pytest.raises(AttributesNotFoundError) as exc_info:
            await generate_native_schema(uuid4(), "NonExistentClass", db=MagicMock())

    assert exc_info.value.status_code == 404
    assert "No attributes found for NonExistentClass" in exc_info.value.message


@pytest.mark.parametrize(
    "code, expected_status",
    [
        ("", 422),
        ("  \n\t", 422),
        ("```yaml\n```", 422),
        ("```groovy\n```", 422),
        ("objectClasses: {User: {attributes: {name: null}}}", 200),
        ("objectClasses: {User: {search: {endpoints: 42}}}", 422),
        ('objectClasses: {User: {search: {custom: {implementation: "return ("}}}}', 422),
        # midPoint does not support the embedded object class a complexType declares.
        ("objectClasses: {User: {attributes: {name: {complexType: UserName}}}}", 422),
        ('objectClass("User") { attribute("name") { complexType "UserName" } }', 422),
        (
            "objectClasses: {User: {update: {endpoints: [{path: /users, "
            "supportedAttributes: [{name: status, value: &loop [*loop]}]}]}}}",
            422,
        ),
    ],
)
def test_manual_yaml_override_http_contract(code, expected_status):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.core.db import get_db
    from src.modules.codegen.routes.native_schema import router

    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: MagicMock()
    session_id = uuid4()
    repo = MagicMock()
    repo.session_exists = AsyncMock(return_value=True)
    repo.update_session = AsyncMock()
    with patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=repo):
        response = TestClient(app).put(f"/{session_id}/classes/User/native-schema", json={"code": code})
    assert response.status_code == expected_status
    if expected_status == 422:
        assert response.json()["detail"][0]["loc"] == ["body", "code"]
        repo.update_session.assert_not_awaited()
    else:
        assert response.json() == {
            "message": "Native schema for user overridden successfully",
            "sessionId": str(session_id),
            "objectClass": "user",
        }
        repo.update_session.assert_awaited_once_with(
            session_id, {"userNativeSchemaOutput": {"format": "YAML", "code": code}}
        )


@pytest.mark.parametrize("path", ["classes/user/native-schema", "classes/user/create"])
def test_finished_empty_codegen_status_http_contract(path):
    """Empty generated code keeps ``"format": null`` in the result, also on routes that leave out empty fields."""
    from fastapi.testclient import TestClient

    from src.app import create_api
    from src.shared.job_types import NO_CODE_GENERATED

    job_id = uuid4()
    session_id = uuid4()
    with (
        patch("src.modules.codegen.routes.native_schema.SessionRepository"),
        patch("src.modules.codegen.routes.operations.SessionRepository"),
        patch("src.modules.codegen.routes.native_schema.ensure_session_exists", new_callable=AsyncMock),
        patch("src.modules.codegen.routes.operations.ensure_session_exists", new_callable=AsyncMock),
        patch(
            "src.modules.codegen.routes.native_schema.resolve_session_job_id",
            new_callable=AsyncMock,
            return_value=job_id,
        ),
        patch(
            "src.modules.codegen.routes.operations.resolve_session_job_id", new_callable=AsyncMock, return_value=job_id
        ),
        patch(
            "src.api.responses.get_job_status",
            new_callable=AsyncMock,
            return_value={
                "jobId": str(job_id),
                "status": "finished",
                "result": {"format": None, "code": ""},
                "errors": [NO_CODE_GENERATED],
            },
        ),
    ):
        response = TestClient(create_api()).get(f"/api/v1/codegen/{session_id}/{path}")
    assert response.status_code == 200, response.text
    assert response.json()["status"] == "finished"
    assert response.json()["result"] == {"format": None, "code": ""}
    assert response.json()["errors"] == [NO_CODE_GENERATED]


@pytest.mark.parametrize(
    ("attributes", "expected_status"),
    [({"attributes": {}}, 200), ({"attributes": {"login": {"type": "string"}}}, 422)],
    ids=["empty-attributes-schedule-a-job", "stale-payload-is-rejected"],
)
def test_sql_native_schema_without_attributes_http_contract(attributes, expected_status):
    """Empty SQL attributes (no relevant documentation) schedule a job; only a stale payload is a 422."""
    from fastapi import Request
    from fastapi.testclient import TestClient

    from src.app import create_api
    from src.auth.context import AuthContext, AuthMode
    from src.auth.dependencies import authenticate_request
    from src.config import config
    from src.core.db import get_db

    async def authenticate(request: Request):
        request.state.auth = AuthContext(AuthMode.dev)

    app = create_api()
    app.dependency_overrides[authenticate_request] = authenticate
    app.dependency_overrides[get_db] = lambda: MagicMock()
    session_id = uuid4()
    job_id = uuid4()
    repo = MagicMock()
    repo.session_exists = AsyncMock(return_value=True)
    repo.get_session_data = AsyncMock(return_value=attributes)
    repo.update_session = AsyncMock()

    with (
        patch("src.modules.codegen.routes.native_schema.SessionRepository", return_value=repo),
        patch(
            "src.modules.codegen.orchestration.resolve_effective_api_type",
            new_callable=AsyncMock,
            return_value=ApiType.SQL,
        ),
        patch(
            "src.modules.codegen.orchestration.schedule_coroutine_job",
            new_callable=AsyncMock,
            return_value=job_id,
        ) as schedule,
    ):
        response = TestClient(app).post(f"{config.app.api_base_url}/v1/codegen/{session_id}/classes/role/native-schema")

    assert response.status_code == expected_status
    if expected_status == 200:
        assert response.json() == {"jobId": str(job_id)}
        schedule.assert_awaited_once()
    else:
        assert response.json()["error"]["code"] == "sql_physical_schema_not_found"
        schedule.assert_not_awaited()
