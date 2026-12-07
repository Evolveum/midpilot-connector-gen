# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest

from src.modules.digester.schemas import (
    BaseAPIEndpoint,
    InfoMetadata,
    RestAvailabilityInfo,
    ScimAvailabilityInfo,
    SqlAvailabilityInfo,
)
from src.session.info_metadata import (
    extract_base_api_url,
    extract_database_name,
    get_session_connection_target,
    is_sql_api,
    resolve_effective_api_type,
    resolve_session_api_type,
)
from src.shared.enums import ApiType


def _stored(metadata: InfoMetadata) -> dict:
    """Wrap an InfoMetadata payload the way it is persisted under a session."""
    return {"infoMetadata": metadata.model_dump(by_alias=True)}


_REST_URL = "https://h/api/v2/"
_SCIM_URL = "https://h/scim/v2/"

_REST_AND_SCIM = _stored(
    InfoMetadata(
        api_type=[ApiType.REST, ApiType.SCIM],
        rest_availability=RestAvailabilityInfo(
            base_api_endpoint=[BaseAPIEndpoint(uri=_REST_URL, api_type=ApiType.REST)]
        ),
        scim_availability=ScimAvailabilityInfo(
            base_api_endpoint=[BaseAPIEndpoint(uri=_SCIM_URL, api_type=ApiType.SCIM)]
        ),
    )
)
_SCIM_SESSION_WITH_ONLY_A_REST_BLOCK = _stored(
    InfoMetadata(
        api_type=[ApiType.SCIM],
        rest_availability=RestAvailabilityInfo(base_api_endpoint=[BaseAPIEndpoint(uri=_REST_URL)]),
    )
)
_REST_AND_SQL = _stored(
    InfoMetadata(
        api_type=[ApiType.REST, ApiType.SQL],
        rest_availability=RestAvailabilityInfo(base_api_endpoint=[BaseAPIEndpoint(uri=_REST_URL)]),
        sql_availability=SqlAvailabilityInfo(database_name="hr_db"),
    )
)


@pytest.mark.parametrize(
    ("api_types", "expected"),
    [
        pytest.param([], ApiType.REST, id="defaults-to-rest"),
        pytest.param(["rest", "sql"], ApiType.SQL, id="prefers-sql"),
        pytest.param([" scim "], ApiType.SCIM, id="scim-case-insensitively"),
    ],
)
def test_resolve_session_api_type(api_types, expected):
    assert resolve_session_api_type(api_types) == expected


def test_is_sql_api_detects_sql_case_insensitively():
    assert is_sql_api([" sql "])


@pytest.mark.parametrize(
    ("stored", "protocol", "expected"),
    [
        pytest.param(
            _stored(
                InfoMetadata(
                    api_type=[ApiType.REST],
                    rest_availability=RestAvailabilityInfo(base_api_endpoint=[BaseAPIEndpoint(uri=_REST_URL)]),
                )
            ),
            None,
            _REST_URL,
            id="rest-session-reads-rest-block",
        ),
        # SCIM is the resolved protocol when both REST and SCIM are present, so its block wins.
        pytest.param(_REST_AND_SCIM, None, _SCIM_URL, id="rest-and-scim-session-prefers-scim-block"),
        pytest.param(_REST_AND_SCIM, ApiType.REST, _REST_URL, id="explicit-rest"),
        pytest.param(_REST_AND_SCIM, ApiType.SCIM, _SCIM_URL, id="explicit-scim"),
        pytest.param(_SCIM_SESSION_WITH_ONLY_A_REST_BLOCK, None, _REST_URL, id="falls-back-to-other-http-block"),
        pytest.param(_SCIM_SESSION_WITH_ONLY_A_REST_BLOCK, ApiType.SCIM, "", id="explicit-protocol-does-not-fall-back"),
        pytest.param(_stored(InfoMetadata(api_type=[ApiType.SQL])), None, "", id="no-endpoints"),
        pytest.param(None, None, "", id="no-metadata"),
    ],
)
def test_extract_base_api_url(stored, protocol, expected):
    assert extract_base_api_url(stored, protocol) == expected


@pytest.mark.parametrize(
    ("stored", "protocol", "expected"),
    [
        pytest.param(
            _stored(InfoMetadata(api_type=[ApiType.SQL], sql_availability=SqlAvailabilityInfo(database_name="hr_db"))),
            None,
            "hr_db",
            id="sql-session-reads-sql-block",
        ),
        pytest.param(_REST_AND_SQL, ApiType.REST, "", id="explicit-rest"),
        pytest.param(_REST_AND_SQL, ApiType.SCIM, "", id="explicit-scim"),
        pytest.param(_REST_AND_SQL, ApiType.SQL, "hr_db", id="explicit-sql"),
        pytest.param(_stored(InfoMetadata(api_type=[ApiType.REST])), None, "", id="non-sql-session"),
        pytest.param(None, None, "", id="no-metadata"),
    ],
)
def test_extract_database_name(stored, protocol, expected):
    assert extract_database_name(stored, protocol) == expected


@pytest.mark.asyncio
async def test_resolve_effective_api_type_uses_override_without_db_lookup():
    """An explicit override wins and the session metadata is never read."""
    with patch("src.session.info_metadata.get_session_api_types", new_callable=AsyncMock) as mock_get_api_types:
        result = await resolve_effective_api_type(uuid4(), ApiType.SCIM)

    assert result == ApiType.SCIM
    mock_get_api_types.assert_not_awaited()


@pytest.mark.asyncio
async def test_resolve_effective_api_type_falls_back_to_session_metadata():
    """Without an override the protocol is derived from the stored apiType metadata."""
    with patch(
        "src.session.info_metadata.get_session_api_types",
        new_callable=AsyncMock,
        return_value=["sql"],
    ) as mock_get_api_types:
        result = await resolve_effective_api_type(uuid4(), None)

    assert result == ApiType.SQL
    mock_get_api_types.assert_awaited_once()


@pytest.mark.asyncio
async def test_get_session_connection_target_honors_explicit_protocol():
    session_id = uuid4()
    stored = _stored(
        InfoMetadata(
            api_type=[ApiType.REST, ApiType.SCIM, ApiType.SQL],
            rest_availability=RestAvailabilityInfo(
                base_api_endpoint=[BaseAPIEndpoint(uri="https://h/api/v2/", api_type=ApiType.REST)]
            ),
            scim_availability=ScimAvailabilityInfo(
                base_api_endpoint=[BaseAPIEndpoint(uri="https://h/scim/v2/", api_type=ApiType.SCIM)]
            ),
            sql_availability=SqlAvailabilityInfo(database_name="hr_db"),
        )
    )

    with patch(
        "src.session.info_metadata.load_session_metadata",
        new_callable=AsyncMock,
        return_value=stored,
    ):
        rest_target = await get_session_connection_target(session_id, protocol=ApiType.REST)
        scim_target = await get_session_connection_target(session_id, protocol=ApiType.SCIM)
        sql_target = await get_session_connection_target(session_id, protocol=ApiType.SQL)

    assert rest_target == ("https://h/api/v2/", "")
    assert scim_target == ("https://h/scim/v2/", "")
    assert sql_target == ("", "hr_db")
