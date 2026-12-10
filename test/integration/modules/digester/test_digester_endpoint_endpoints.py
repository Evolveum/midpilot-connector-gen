# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Integration tests for digester class-endpoints endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.modules.digester.errors import EndpointExtractionNotSupportedError
from src.modules.digester.routes.endpoints import (
    extract_class_endpoints,
    override_class_endpoints,
)
from src.modules.digester.schemas import EndpointsOverride
from src.shared.enums import ApiType


@pytest.mark.asyncio
async def test_extract_class_endpoints_rejects_sql_without_scheduling_a_job():
    """SQL has no endpoint surface; the protocol-specific request is intentionally rejected."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)

    with (
        patch("src.modules.digester.routes.endpoints.SessionRepository", return_value=mock_repo),
        patch(
            "src.modules.digester.orchestration.resolve_effective_api_type",
            new_callable=AsyncMock,
            return_value=ApiType.SQL,
        ),
        patch("src.modules.digester.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
    ):
        with pytest.raises(EndpointExtractionNotSupportedError) as excinfo:
            await extract_class_endpoints(
                session_id=uuid4(),
                object_class="User",
                skip_cache=False,
                api_type=ApiType.SQL,
                db=MagicMock(),
            )

    assert excinfo.value.status_code == 422
    assert excinfo.value.code == "endpoint_extraction_not_supported"
    mock_schedule.assert_not_awaited()


@pytest.mark.asyncio
async def test_override_class_endpoints_success():
    """Test manual override of endpoints."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.update_session = AsyncMock()
    mock_relevant_repo = MagicMock()
    mock_relevant_repo.replace_relevant_chunks_for_result = AsyncMock()

    with (
        patch("src.modules.digester.routes.endpoints.SessionRepository", return_value=mock_repo),
        patch("src.modules.digester.results.RelevantChunkRepository", return_value=mock_relevant_repo),
    ):
        session_id = uuid4()
        response = await override_class_endpoints(
            session_id=session_id,
            object_class="User",
            endpoints=EndpointsOverride.model_validate({"endpoints": [{"method": "GET", "path": "/users"}]}),
            db=MagicMock(),
        )

    mock_repo.session_exists.assert_awaited_once_with(session_id)
    mock_repo.update_session.assert_awaited_once_with(
        session_id,
        {"userEndpointsOutput": {"endpoints": [{"method": "GET", "path": "/users"}]}},
    )
    mock_relevant_repo.replace_relevant_chunks_for_result.assert_awaited_once()
    assert response["message"].startswith("Endpoints for user overridden successfully")
    assert response["sessionId"] == session_id
    assert response["objectClass"] == "user"
