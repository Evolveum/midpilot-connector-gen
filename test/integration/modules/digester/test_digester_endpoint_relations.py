# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Integration tests for digester relations endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from src.app import create_api
from src.core.db import get_db
from src.modules.digester.errors import ObjectClassesNotFoundError
from src.modules.digester.routes.relations import extract_relations, get_relations_status, override_relations
from src.modules.digester.schemas import RelationsOverride, RelationsResponse
from src.shared.enums import JobStatus


# RELATIONS
@pytest.mark.asyncio
async def test_extract_relations_success():
    """Test extracting relations, given that relevant object classes exist in session."""
    session_id = uuid4()
    job_id = uuid4()

    fake_docs = [{"docId": "page-1", "chunkId": "doc-1", "content": "fake content for testing"}]

    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.get_session_data = AsyncMock(return_value={"objectClasses": [{"name": "User", "relevant": "true"}]})
    mock_repo.update_session = AsyncMock()

    with (
        patch("src.modules.digester.routes.relations.SessionRepository", return_value=mock_repo),
        patch(
            "src.modules.digester.orchestration.filter_documentation_items",
            new_callable=AsyncMock,
            return_value=fake_docs,
        ),
        patch("src.modules.digester.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
    ):
        mock_schedule.return_value = job_id

        response = await extract_relations(
            session_id=session_id,
            skip_cache=False,
            db=MagicMock(),
        )

        assert response.jobId == job_id
        mock_repo.session_exists.assert_awaited_once_with(session_id)
        mock_repo.get_session_data.assert_awaited_once_with(session_id, "objectClassesOutput")
        mock_schedule.assert_awaited_once()
        # The object classes travel in the job input; the session pointer keeps no copy of them.
        assert mock_schedule.await_args.kwargs["input_payload"]["relevantObjectClasses"] == {
            "objectClasses": [{"name": "User", "relevant": "true"}]
        }
        mock_repo.update_session.assert_awaited_once_with(
            session_id, {"relationsJobId": str(job_id), "relationsInput": {"skipCache": False}}
        )


@pytest.mark.asyncio
async def test_extract_relations_no_classes():
    """If there are no relevant object classes in the session, it should raise 404."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.get_session_data = AsyncMock(return_value=None)

    with (
        patch("src.modules.digester.routes.relations.SessionRepository", return_value=mock_repo),
        patch("src.modules.digester.orchestration.filter_documentation_items", new_callable=AsyncMock, return_value=[]),
    ):
        session_id = uuid4()
        with pytest.raises(ObjectClassesNotFoundError) as exc_info:
            await extract_relations(session_id=session_id, db=MagicMock())

    assert exc_info.value.status_code == 404
    assert "no object classes" in exc_info.value.message.lower()
    mock_repo.get_session_data.assert_awaited_once_with(session_id, "objectClassesOutput")


@pytest.mark.asyncio
async def test_get_relations_status_found():
    """Test getting relations extraction status."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    job_id = uuid4()
    mock_repo.get_session_data = AsyncMock(return_value=str(job_id))

    fake_status = MagicMock(
        jobId=job_id,
        status=JobStatus.finished,
        result=RelationsResponse(relations=[]),
    )

    with (
        patch("src.modules.digester.routes.relations.SessionRepository", return_value=mock_repo),
        patch(
            "src.modules.digester.routes.relations.build_typed_job_status_response",
            new_callable=AsyncMock,
            return_value=fake_status,
        ) as mock_status_builder,
    ):
        session_id = uuid4()
        response = await get_relations_status(
            session_id=session_id,
            jobId=None,
            db=MagicMock(),
        )

    assert response.jobId == job_id
    assert response.status == JobStatus.finished
    mock_repo.session_exists.assert_awaited_once_with(session_id)
    mock_repo.get_session_data.assert_awaited_once_with(session_id, "relationsJobId")
    mock_status_builder.assert_awaited_once()


@pytest.mark.asyncio
async def test_override_relations_success():
    """Test manual override of relations."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.update_session = AsyncMock()

    relations_payload = RelationsOverride.model_validate(
        {
            "relations": [
                {
                    "subject": "user",
                    "object": "group",
                    "subjectAttribute": "groups",
                    "objectAttribute": "",
                    "shortDescription": "",
                    "name": "user_to_group",
                    "displayName": "User to Group",
                }
            ]
        }
    )

    with patch("src.modules.digester.routes.relations.SessionRepository", return_value=mock_repo):
        session_id = uuid4()
        response = await override_relations(
            session_id=session_id,
            relations=relations_payload,
            db=MagicMock(),
        )

    mock_repo.session_exists.assert_awaited_once_with(session_id)
    mock_repo.update_session.assert_awaited_once_with(
        session_id,
        {"relationsOutput": relations_payload.model_dump(by_alias=True, mode="json")},
    )
    assert response["message"].startswith("Relations overridden successfully")
    assert response["sessionId"] == session_id


def test_session_removed_while_documentation_is_loaded_keeps_the_session_not_found_contract():
    """The documents layer reports a missing session with the same 404 body as the session layer."""
    app = create_api()
    app.dependency_overrides[get_db] = lambda: MagicMock()
    session_id = uuid4()
    route_repo = MagicMock()
    route_repo.session_exists = AsyncMock(return_value=True)
    filter_repo = MagicMock()
    filter_repo.session_exists = AsyncMock(return_value=False)

    with (
        patch("src.modules.digester.routes.relations.SessionRepository", return_value=route_repo),
        patch("src.documents.filtering.filter.SessionRepository", return_value=filter_repo),
        patch("src.modules.digester.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
    ):
        response = TestClient(app).post(f"/api/v1/digester/{session_id}/relations")

    assert response.status_code == 404
    assert response.json() == {"error": {"code": "session_not_found", "message": f"Session {session_id} not found"}}
    mock_schedule.assert_not_awaited()
