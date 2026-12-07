# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""REST connector workflow through the whole application, with a fake LLM.

midPoint uploads an OpenAPI document, then the digester extracts metadata, object classes,
attributes and endpoints, codegen writes the search script, and /fix repairs it from a midPoint
error.
"""

import json
from typing import Any

from src.documents.processing.schema import LlmChunkOutput
from src.modules.codegen.schema import ConnectorFixLLMResponse, ConnectorFixScriptUpdate
from src.modules.digester.enums import ConfidenceLevel, EndpointType
from src.modules.digester.schemas.attributes import (
    AttributeBooleanFlagsBuildResponse,
    AttributeBuildResponse,
    AttributeDedupResponse,
    AttributeDiscoveryResponse,
    AttributeTypeFormatBuildResponse,
    DiscoveryAttribute,
)
from src.modules.digester.schemas.common import DocSequenceMarker
from src.modules.digester.schemas.endpoints import (
    EndpointParamInfo,
    ExtractedEndpointInfo,
    ExtractedEndpointResponse,
)
from src.modules.digester.schemas.metadata import (
    ApiTypeResponse,
    BaseAPIEndpoint,
    InfoExtractionResponse,
    InfoMetadataExtraction,
)
from src.modules.digester.schemas.object_classes import (
    ExtendedObjectClass,
    ObjectClassesConfidenceResponse,
    ObjectClassesExtendedResponse,
    ObjectClassWithConfidence,
)
from src.shared.enums import ApiType

SEARCH_CODE = """objectClass("User") {
    search {
        endpoint("users") {
            singleResult false
        }
    }
}"""

FIXED_SEARCH_CODE = """objectClass("User") {
    search {
        endpoint("users") {
            singleResult false
            emptyFilterSupported true
        }
    }
}"""

USER_ATTRIBUTES = {
    "id": "Unique user identifier.",
    "userName": "Login name.",
    "email": "Primary email address.",
}

USER_SCHEMA = {
    "type": "object",
    "properties": {
        name: {"type": "string", "description": description} for name, description in USER_ATTRIBUTES.items()
    },
}

OPENAPI = {
    "openapi": "3.0.3",
    "info": {"title": "Example HR API", "version": "1.0"},
    "servers": [{"url": "https://hr.example.com/api/v1"}],
    "paths": {
        "/users": {
            "get": {
                "summary": "List users",
                "responses": {
                    "200": {
                        "description": "All users",
                        "content": {
                            "application/json": {
                                "schema": {"type": "array", "items": {"$ref": "#/components/schemas/User"}}
                            }
                        },
                    }
                },
            }
        },
    },
    "components": {"schemas": {"User": USER_SCHEMA}},
}

DIGESTER_REPLIES = {
    "Analyze one documentation chunk": LlmChunkOutput(
        summary="OpenAPI specification of the Example HR API with user endpoints.",
        num_endpoints=2,
        tags=["REST", "User"],
        category="spec_json",
        num_defined_object_classes=1,
    ),
    InfoExtractionResponse: InfoExtractionResponse(
        info_metadata=InfoMetadataExtraction(
            name="Example HR API",
            application_version="1.0",
            base_api_endpoint=[
                BaseAPIEndpoint(uri="https://hr.example.com/api/v1/", type=EndpointType.CONSTANT, api_type=ApiType.REST)
            ],
        )
    ),
    ApiTypeResponse: ApiTypeResponse(api_type=[ApiType.REST]),
    ObjectClassesExtendedResponse: ObjectClassesExtendedResponse(
        object_classes=[ExtendedObjectClass(name="User", description="A person who can log in to the HR system.")]
    ),
    ObjectClassesConfidenceResponse: ObjectClassesConfidenceResponse(
        object_classes=[
            ObjectClassWithConfidence(
                name="User", description="A person who can log in to the HR system.", confidence=ConfidenceLevel.HIGH
            )
        ]
    ),
    AttributeDiscoveryResponse: AttributeDiscoveryResponse(
        attributes=[
            DiscoveryAttribute(
                name=name,
                description=description,
                relevant_sequences=[DocSequenceMarker(start_sequence=f'"{name}": {{', end_sequence=f'"{description}"')],
            )
            for name, description in USER_ATTRIBUTES.items()
        ]
    ),
    AttributeDedupResponse: AttributeDedupResponse(duplicates=[], to_be_deleted=[]),
    AttributeTypeFormatBuildResponse: AttributeTypeFormatBuildResponse(type="string"),
    AttributeBooleanFlagsBuildResponse: AttributeBooleanFlagsBuildResponse(readable=True, multivalue=False),
    # One reply serves every attribute: the name and the empty fields of the reply are not applied.
    AttributeBuildResponse: AttributeBuildResponse(name="id", type="string", readable=True),
    ExtractedEndpointResponse: ExtractedEndpointResponse(
        endpoints=[
            ExtractedEndpointInfo(path="/users", method="GET", description="List users", suggested_use=["getAll"])
        ]
    ),
    EndpointParamInfo: EndpointParamInfo(
        description="List users", response_content_type="application/json", suggested_use=["getAll"]
    ),
}

LLM_REPLIES = {
    **DIGESTER_REPLIES,
    "Generate the requested search artifact": SEARCH_CODE,
    "You are a Groovy cleanup assistant": SEARCH_CODE,
    ConnectorFixLLMResponse: ConnectorFixLLMResponse(
        fixed_scripts=[
            ConnectorFixScriptUpdate(
                operation_key="userSearchAll", code=FIXED_SEARCH_CODE, reason="Search without a filter is supported."
            )
        ]
    ),
}


def _digest_documentation(application) -> tuple[str, dict[str, Any]]:
    """Upload the OpenAPI document to a new session and run the digester steps midPoint runs."""
    session_id = application.create_session()
    application.upload_documentation(session_id, "openapi.json", json.dumps(OPENAPI).encode(), "application/json")
    base = f"/digester/{session_id}"
    return session_id, {
        "metadata": application.run_job(f"{base}/metadata")["infoMetadata"],
        "objectClasses": application.run_job(f"{base}/classes")["objectClasses"],
        "attributes": application.run_job(f"{base}/classes/User/attributes")["attributes"],
        "endpoints": application.run_job(f"{base}/classes/User/endpoints")["endpoints"],
    }


def _without_documentation_references(value: Any) -> Any:
    """The value without the chunk references, which differ between sessions."""
    if isinstance(value, dict):
        return {
            key: _without_documentation_references(item)
            for key, item in value.items()
            if key not in ("relevantDocumentations", "relevant_sequences")
        }
    if isinstance(value, list):
        return [_without_documentation_references(item) for item in value]
    return value


def test_rest_connector_workflow(application) -> None:
    application.fake_llm.replies = LLM_REPLIES
    session_id, results = _digest_documentation(application)

    metadata = results["metadata"]
    assert metadata["apiType"] == ["rest"]
    assert metadata["restAvailability"]["baseApiEndpoint"] == [
        {"uri": "https://hr.example.com/api/v1/", "type": "constant"}
    ]
    assert [(item["name"], item["confidence"]) for item in results["objectClasses"]] == [("User", "high")]
    assert sorted(results["attributes"]) == ["email", "id", "userName"]
    assert results["attributes"]["userName"]["description"] == "Login name."
    assert [(item["method"], item["path"], item["suggestedUse"]) for item in results["endpoints"]] == [
        ("GET", "/users", ["getAll"])
    ]

    search = application.run_job(f"/codegen/{session_id}/classes/User/search/all")
    assert search == {"code": SEARCH_CODE, "format": "GROOVY"}

    fix = application.run_job(
        f"/codegen/{session_id}/classes/User/fix",
        json_body={"midpointErrors": ["Search without a filter is not supported"]},
    )
    assert [script["code"] for script in fix["scripts"]] == [FIXED_SEARCH_CODE]
    assert fix["rejectedScripts"] == []
    assert application.fake_llm.unused_replies() == []


def test_same_documentation_in_a_new_session_reuses_the_digester_results(application) -> None:
    application.fake_llm.replies = DIGESTER_REPLIES
    _, first = _digest_documentation(application)
    calls_of_first_session = application.fake_llm.calls

    _, second = _digest_documentation(application)

    assert application.fake_llm.calls == calls_of_first_session
    assert _without_documentation_references(second) == _without_documentation_references(first)
    # The reused results point to the documents of the new session.
    assert second["objectClasses"][0]["relevantDocumentations"] != first["objectClasses"][0]["relevantDocumentations"]
