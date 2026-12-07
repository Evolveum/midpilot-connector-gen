# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""SCIM connector workflow through the whole application, with a fake LLM.

midPoint uploads a SCIM resource export, then the digester extracts metadata, object classes
and attributes, codegen writes the search script, and /fix repairs it from a midPoint error.
"""

import json

from src.modules.codegen.schema import ConnectorFixLLMResponse, ConnectorFixScriptUpdate
from src.modules.digester.enums import ConfidenceLevel
from src.modules.digester.schemas.metadata import ApiTypeResponse, InfoExtractionResponse, InfoMetadataExtraction
from src.modules.digester.schemas.object_classes import ObjectClassesConfidenceResponse, ObjectClassWithConfidence
from src.shared.enums import ApiType

SEARCH_CODE = """objectClass("User") {
    search {
        endpoint("Users") {
            singleResult false
        }
    }
}"""

FIXED_SEARCH_CODE = """objectClass("User") {
    search {
        endpoint("Users") {
            singleResult false
            emptyFilterSupported true
        }
    }
}"""

USER_SCHEMA = {
    "id": "urn:ietf:params:scim:schemas:core:2.0:User",
    "name": "User",
    "description": "User Account",
    "attributes": [
        {"name": "userName", "type": "string", "multiValued": False, "required": True, "mutability": "readWrite"},
        {"name": "displayName", "type": "string", "multiValued": False, "required": False, "mutability": "readWrite"},
        {"name": "active", "type": "boolean", "multiValued": False, "required": False, "mutability": "readWrite"},
    ],
}

LLM_REPLIES = {
    InfoExtractionResponse: InfoExtractionResponse(info_metadata=InfoMetadataExtraction(name="Example SCIM")),
    ApiTypeResponse: ApiTypeResponse(api_type=[ApiType.SCIM]),
    ObjectClassesConfidenceResponse: ObjectClassesConfidenceResponse(
        object_classes=[
            ObjectClassWithConfidence(name="User", description="User Account", confidence=ConfidenceLevel.HIGH)
        ]
    ),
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


def _user_resource_export() -> bytes:
    """A conndev SCIM resource export of the ``User`` resource, as midPoint uploads it."""
    return json.dumps(
        {
            "schema": USER_SCHEMA["id"],
            "primarySchema": json.dumps(USER_SCHEMA),
            "endpoint": "/Users",
            "name": "User",
            "schemaExtensions": "[]",
            "id": "User",
        }
    ).encode()


def test_scim_connector_workflow(application) -> None:
    application.fake_llm.replies = LLM_REPLIES
    session_id = application.create_session()
    application.upload_documentation(session_id, "conndev_User.json", _user_resource_export(), "application/json")

    metadata = application.run_job(f"/digester/{session_id}/metadata")["infoMetadata"]
    assert metadata["apiType"] == ["scim"]

    object_classes = application.run_job(f"/digester/{session_id}/classes")["objectClasses"]
    assert [(item["name"], item["confidence"]) for item in object_classes] == [("User", "high")]

    attributes = application.run_job(f"/digester/{session_id}/classes/User/attributes")["attributes"]
    assert sorted(attributes) == ["active", "displayName", "userName"]
    assert attributes["userName"]["mandatory"] is True
    assert attributes["active"]["type"] == "boolean"

    search = application.run_job(f"/codegen/{session_id}/classes/User/search/all")
    assert search == {"code": SEARCH_CODE, "format": "GROOVY"}

    fix = application.run_job(
        f"/codegen/{session_id}/classes/User/fix",
        json_body={"midpointErrors": ["Search without a filter is not supported"]},
    )
    assert [script["code"] for script in fix["scripts"]] == [FIXED_SEARCH_CODE]
    assert fix["rejectedScripts"] == []
    assert application.fake_llm.unused_replies() == []
