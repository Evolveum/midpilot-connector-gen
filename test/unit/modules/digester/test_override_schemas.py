# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""The result of a GET endpoint can be sent back to the PUT endpoint, which stores it unchanged."""

from typing import Any

import pytest
from pydantic import BaseModel, TypeAdapter

from src.modules.digester.schemas import (
    SCIM_SERVICE_PROVIDER_CONFIG_URN,
    AttributeResponse,
    AttributesOverrideBody,
    ConnectivityEndpointResponse,
    ConnectivityEndpointsOverride,
    EndpointResponse,
    EndpointsOverride,
    InfoOverride,
    InfoResponse,
    ObjectClassDetailOverride,
    ObjectClassesOverride,
    ObjectClassesResponse,
    RelationsOverride,
    RelationsResponse,
)

REFERENCE = {"docId": "doc-1", "chunkId": "chunk-1"}
SEQUENCE = {"startSequence": "from", "endSequence": "to"}
REST_ATTRIBUTE = {"type": "string", "relevantDocumentations": [REFERENCE], "relevant_sequences": []}
SCIM_ATTRIBUTE = {"type": "string", "scimAttribute": "emails[0].value"}
SQL_ATTRIBUTE = {
    "type": "integer",
    "table": "app_user",
    "column": "id",
    "primaryKey": True,
    "foreignKey": {"referencedTable": "person", "referencedColumn": "id"},
    "nullable": False,
    "defaultValue": 0,
}
SQL_CONTEXT = {"physicalTable": {"table": "app_user"}, "connectorObjectClass": {"name": "app_user"}}
SCIM_CAPABILITIES = {
    "schemas": [SCIM_SERVICE_PROVIDER_CONFIG_URN],
    "patch": {"supported": True},
    "bulk": {"supported": False, "maxOperations": 0},
    "filter": {"supported": True, "maxResults": 200},
    "changePassword": {"supported": False},
    "sort": {"supported": False},
    "etag": {"supported": False},
    "authenticationSchemes": [{"name": "Bearer", "type": "oauthbearertoken"}],
    "meta": {"resourceType": "ServiceProviderConfig"},
}
ENDPOINT = {
    "path": "/Users",
    "method": "GET",
    "description": "List users",
    "suggestedUse": ["list"],
    "parameters": [{"name": "filter", "location": "query", "type": "string"}],
    "relevantDocumentations": [REFERENCE],
}
OBJECT_CLASS = {
    "name": "User",
    "description": "A user",
    "confidence": "high",
    "relevantDocumentations": [REFERENCE],
}


def _sent(model: Any, body: Any) -> Any:
    return TypeAdapter(model).validate_python(body).model_dump(by_alias=True, exclude_unset=True, mode="json")


@pytest.mark.parametrize(
    ("response_model", "override_model", "result"),
    [
        (ObjectClassesResponse, ObjectClassesOverride, {"objectClasses": [OBJECT_CLASS]}),
        (AttributeResponse, AttributesOverrideBody, {"attributes": {"id": REST_ATTRIBUTE}}),
        (
            AttributeResponse,
            AttributesOverrideBody,
            {"attributes": {"mail": SCIM_ATTRIBUTE}, "scimContext": {"resource": {"endpoint": "/Users"}}},
        ),
        (AttributeResponse, AttributesOverrideBody, {"attributes": {"id": SQL_ATTRIBUTE}, "sqlContext": SQL_CONTEXT}),
        (EndpointResponse, EndpointsOverride, {"endpoints": [ENDPOINT], "scimCapabilities": SCIM_CAPABILITIES}),
    ],
)
def test_result_is_stored_as_it_was_returned(
    response_model: type[BaseModel], override_model: Any, result: dict[str, Any]
) -> None:
    returned = response_model.model_validate(result).model_dump(by_alias=True, mode="json")

    assert _sent(override_model, returned) == returned


def test_object_class_detail_is_stored_as_it_was_returned() -> None:
    """The detail is returned without a response model, so its nested parts can have the stored shape."""
    returned = {
        **OBJECT_CLASS,
        "relevantDocumentations": [{**REFERENCE, "relevantSequence": SEQUENCE}],
        "attributes": {"id": {**SQL_ATTRIBUTE, "relevant_sequences": [{"chunkId": "chunk-1", **SEQUENCE}]}},
        "endpoints": [ENDPOINT],
        "scimContext": {"resource": {"endpoint": "/Users"}},
        "sqlContext": SQL_CONTEXT,
    }

    assert _sent(ObjectClassDetailOverride, returned) == returned


def test_direct_attribute_map_keeps_names_and_contexts_apart() -> None:
    body = {"id": {"type": "string"}, "__NAME__": {"type": None}, "scimContext": {"resource": {}}}

    assert _sent(AttributesOverrideBody, body) == body


@pytest.mark.parametrize(
    ("response_model", "override_model", "result"),
    [
        (
            RelationsResponse,
            RelationsOverride,
            {"relations": [{"name": "a_to_b", "displayName": "A to B", "subject": "a", "object": "b"}]},
        ),
        (
            ConnectivityEndpointResponse,
            ConnectivityEndpointsOverride,
            {"endpoints": [{"path": "/me", "method": "get", "description": "Current user"}]},
        ),
        (InfoResponse, InfoOverride, {"infoMetadata": None}),
        (InfoResponse, InfoOverride, {"infoMetadata": {"name": "Example", "apiType": ["OpenAPI", "rest", "dummy"]}}),
        (
            InfoResponse,
            InfoOverride,
            {
                "infoMetadata": {
                    "apiType": ["scim", "sql"],
                    "scimAvailability": {
                        "baseApiEndpoint": [{"uri": "https://example.com/scim", "type": "dynamic"}],
                        "status": "paid",
                        "requiredPlan": "Enterprise",
                        "sources": ["documentation"],
                        "confidence": 0.5,
                    },
                    "sqlAvailability": {"databaseName": "example"},
                }
            },
        ),
    ],
)
def test_strict_model_stores_the_same_data_as_the_result_model(
    response_model: type[BaseModel], override_model: type[BaseModel], result: dict[str, Any]
) -> None:
    expected = response_model.model_validate(result).model_dump(by_alias=True, mode="json")

    assert override_model.model_validate(result).model_dump(by_alias=True, mode="json") == expected
    assert override_model.model_validate(expected).model_dump(by_alias=True, mode="json") == expected
