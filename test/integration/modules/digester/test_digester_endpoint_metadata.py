# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Integration tests for digester metadata endpoints."""

from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from pydantic import ValidationError

from src.modules.digester.routes.metadata import restore_metadata
from src.modules.digester.schemas import InfoResponse


@pytest.mark.asyncio
async def test_restore_metadata_success():
    """Test manual restore of metadata output."""
    mock_repo = MagicMock()
    mock_repo.session_exists = AsyncMock(return_value=True)
    mock_repo.update_session = AsyncMock()

    payload = InfoResponse.model_validate(
        {
            "infoMetadata": {
                "name": "OpenProject",
                "apiType": ["rest"],
                "apiVersion": "3",
                "restAvailability": {
                    "baseApiEndpoint": [{"uri": "https://example.com/api", "type": ""}],
                },
                "applicationVersion": "12.1.0",
            }
        }
    )

    with patch("src.modules.digester.routes.metadata.SessionRepository", return_value=mock_repo):
        session_id = uuid4()
        response = await restore_metadata(
            session_id=session_id,
            metadata=payload,
            db=MagicMock(),
        )

    mock_repo.session_exists.assert_awaited_once_with(session_id)
    mock_repo.update_session.assert_awaited_once_with(
        session_id,
        {"metadataOutput": payload.model_dump(by_alias=True)},
    )
    assert response["message"].startswith("Metadata updated successfully")
    assert response["sessionId"] == session_id


def test_restore_metadata_rejects_legacy_flat_metadata_contract():
    """The restore contract no longer accepts flat connectivity fields."""
    with pytest.raises(ValidationError) as exc:
        InfoResponse.model_validate(
            {
                "infoMetadata": {
                    "name": "OpenProject",
                    "apiType": ["rest"],
                    "baseApiEndpoint": [{"uri": "https://example.com/api", "type": ""}],
                    "databaseName": "openproject",
                }
            }
        )

    message = str(exc.value)
    assert "baseApiEndpoint" in message
    assert "databaseName" in message
