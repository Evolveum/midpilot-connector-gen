# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Integration tests for digester object-class endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from src.modules.digester.routes.object_classes import extract_object_classes
from src.session.errors import SessionNotFoundError
from src.shared.enums import GenerationIntent

# CLASSES (object classes)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("requested_intent", "expected_intent"),
    [
        pytest.param(None, GenerationIntent.MANAGEMENT, id="defaults-to-management"),
        pytest.param(GenerationIntent.ITSM, GenerationIntent.ITSM, id="explicit-itsm"),
        pytest.param(GenerationIntent.MANAGEMENT_ITSM, GenerationIntent.MANAGEMENT_ITSM, id="combined"),
    ],
)
async def test_extract_object_classes_passes_the_intent_to_job_worker_and_session(requested_intent, expected_intent):
    """The intent, 'management' when omitted, reaches the job input, the worker call and the session input."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.update_session = AsyncMock()

    with (
        patch("src.modules.digester.routes.object_classes.SessionRepository", return_value=mock_repo),
        patch("src.modules.digester.orchestration.schedule_coroutine_job", new_callable=AsyncMock) as mock_schedule,
    ):
        mock_schedule.return_value = uuid4()

        await extract_object_classes(uuid4(), db=MagicMock(), api_type=None, intent=requested_intent)

        assert mock_schedule.call_args.kwargs["input_payload"]["intent"] == expected_intent.value
        assert mock_schedule.call_args.kwargs["worker_kwargs"]["intent"] == expected_intent
        session_input = mock_repo.update_session.call_args.args[1]
        assert session_input["objectClassesInput"]["intent"] == expected_intent.value


@pytest.mark.asyncio
async def test_extract_object_classes_session_not_found():
    """Test extraction with non-existent session."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=False)

    with patch("src.modules.digester.routes.object_classes.SessionRepository", return_value=mock_repo):
        with pytest.raises(SessionNotFoundError) as exc_info:
            await extract_object_classes(uuid4(), db=MagicMock())

        assert exc_info.value.status_code == 404
        assert "not found" in exc_info.value.message.lower()
