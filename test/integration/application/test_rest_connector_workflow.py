# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""REST connector workflow through the whole application, with a fake LLM.

midPoint uploads an OpenAPI document, then the digester extracts metadata, authentication, object
classes, attributes and endpoints, codegen writes the authorization and search scripts, and /fix
repairs the search script from a midPoint error.
"""

import json
import re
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
from src.modules.digester.schemas.auth import AuthBuildResponse, AuthDedupResponse, AuthResponse, DiscoveryAuth
from src.modules.digester.schemas.common import DocSequenceItem, DocSequenceMarker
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

AUTHORIZATION_CODE = """authorization {
    rest {
        bearer {
        }
    }
}"""

BEARER_DESCRIPTION = "Bearer token from the HR admin console."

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
    "security": [{"bearerAuth": []}],
    "components": {
        "schemas": {"User": USER_SCHEMA},
        "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer", "description": BEARER_DESCRIPTION}},
    },
}

DIGESTER_REPLIES = {
    "Analyze one documentation chunk": LlmChunkOutput(
        summary="OpenAPI specification of the Example HR API with user endpoints.",
        num_endpoints=2,
        tags=["REST", "User", "authentication"],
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
    AuthResponse[DiscoveryAuth]: AuthResponse[DiscoveryAuth](
        auth=[
            DiscoveryAuth(
                name="bearerAuth",
                type="bearer",
                relevant_sequences=[
                    DocSequenceItem(
                        chunk_id="replaced by the digester",
                        start_sequence='"bearerAuth": {',
                        end_sequence=f'"{BEARER_DESCRIPTION}"',
                    )
                ],
            )
        ]
    ),
    AuthDedupResponse: AuthDedupResponse(duplicates=[], to_be_deleted=[]),
    AuthBuildResponse: AuthBuildResponse(name="bearerAuth", type="bearer", quirks=BEARER_DESCRIPTION),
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


def _cleaned_groovy(prompt: str) -> str:
    """Reply to the cleanup prompt with the script it was given, unchanged."""
    match = re.search(r"<groovy_code>\n(.*)\n</groovy_code>", prompt, re.DOTALL)
    assert match, "the cleanup prompt has no <groovy_code> block"
    return match.group(1)


LLM_REPLIES = {
    **DIGESTER_REPLIES,
    "Generate the requested authorization artifact": AUTHORIZATION_CODE,
    "Generate the requested search artifact": SEARCH_CODE,
    "You are a Groovy cleanup assistant": _cleaned_groovy,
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
        "auth": application.run_job(f"{base}/auth")["auth"],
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
            if key not in ("relevantDocumentations", "relevantSequences", "relevant_sequences")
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
    assert [(item["name"], item["type"], item["quirks"]) for item in results["auth"]] == [
        ("bearerAuth", "bearer", BEARER_DESCRIPTION)
    ]
    assert [(item["name"], item["confidence"]) for item in results["objectClasses"]] == [("User", "high")]
    assert sorted(results["attributes"]) == ["email", "id", "userName"]
    assert results["attributes"]["userName"]["description"] == "Login name."
    assert [(item["method"], item["path"], item["suggestedUse"]) for item in results["endpoints"]] == [
        ("GET", "/users", ["getAll"])
    ]

    authorization = application.run_job(
        f"/codegen/{session_id}/authorization",
        json_body={"preferredAuthorizations": [{"name": "bearerAuth", "type": "bearer"}]},
    )
    assert authorization == {"code": AUTHORIZATION_CODE, "format": "GROOVY"}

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


def _midpoint_restore_requests(documents: list[dict[str, Any]], results: dict[str, Any]) -> list[tuple[str, Any]]:
    """The PUT requests midPoint sends to a new session, built from the results it keeps.

    midPoint does not keep the confidence, the superclass or the attribute sequences. It sends the
    relevance as a text and the method in lowercase.
    """

    def references(item: dict[str, Any]) -> list[dict[str, str]]:
        return [{"docId": ref["docId"], "chunkId": ref["chunkId"]} for ref in item["relevantDocumentations"]]

    metadata = results["metadata"]
    base_endpoint = {"baseApiEndpoint": metadata["restAvailability"]["baseApiEndpoint"]}
    flags = ("mandatory", "updatable", "creatable", "readable", "multivalue", "returnedByDefault")
    return [
        (
            "/digester/{id}/metadata",
            {"infoMetadata": {"name": metadata["name"], "apiType": ["rest"], "restAvailability": base_endpoint}},
        ),
        *((f"/session/{{id}}/documentation/{document['docId']}", document) for document in documents),
        (
            "/digester/{id}/classes",
            {
                "objectClasses": [
                    {
                        "name": item["name"],
                        "superclass": None,
                        "description": item["description"],
                        "relevant": "true",
                        "abstract": False,
                        "embedded": False,
                        "relevantDocumentations": references(item),
                    }
                    for item in results["objectClasses"]
                ]
            },
        ),
        (
            "/digester/{id}/classes/User/endpoints",
            {
                "endpoints": [
                    {
                        "path": item["path"],
                        "description": item["description"],
                        "responseContentType": item["responseContentType"],
                        "requestContentType": item["requestContentType"],
                        "method": item["method"].lower(),
                        "suggestedUse": item["suggestedUse"],
                        "relevantDocumentations": references(item),
                    }
                    for item in results["endpoints"]
                ]
            },
        ),
        (
            "/digester/{id}/classes/User/attributes",
            {
                "attributes": {
                    name: {
                        "type": item["type"],
                        "format": item["format"] or "null",
                        "description": item["description"],
                        **{flag: bool(item[flag]) for flag in flags},
                        "scimAttribute": None,
                        "relevantDocumentations": references(item),
                    }
                    for name, item in results["attributes"].items()
                }
            },
        ),
    ]


def test_session_restored_by_midpoint_continues_with_codegen(application) -> None:
    """midPoint recreates a deleted session from its own copy of the results and continues the wizard."""
    application.fake_llm.replies = LLM_REPLIES
    session_id, results = _digest_documentation(application)
    session_url = f"{application.base}/session/{session_id}"
    class_url = f"{application.base}/digester/{session_id}/classes/User"
    documents = application.client.get(f"{session_url}/documentation").json()
    assert application.client.delete(session_url).is_success
    assert application.client.post(session_url).is_success

    for path, body in _midpoint_restore_requests(documents, results):
        response = application.client.put(f"{application.base}{path.format(id=session_id)}", json=body)
        assert response.status_code == 200, f"{path}: {response.text}"

    assert application.client.get(f"{session_url}/documentation").json() == documents
    restored = application.client.get(class_url).json()
    assert restored["relevantDocumentations"] == results["objectClasses"][0]["relevantDocumentations"] != []
    assert [(item["method"], item["path"]) for item in restored["endpoints"]] == [("get", "/users")]
    for name, attribute in results["attributes"].items():
        assert restored["attributes"][name]["description"] == attribute["description"]
        assert restored["attributes"][name]["relevantDocumentations"] == attribute["relevantDocumentations"] != []

    # The returned class can be sent back and nothing changes.
    assert application.client.put(class_url, json=restored).status_code == 200
    assert application.client.get(class_url).json() == restored

    search = application.run_job(f"/codegen/{session_id}/classes/User/search/all")
    assert search == {"code": SEARCH_CODE, "format": "GROOVY"}
