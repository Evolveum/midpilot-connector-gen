# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""SQL connector workflow through the whole application, with a fake LLM.

midPoint uploads a table export, then the digester extracts metadata, object classes and
attributes, codegen writes the search script, and /fix repairs it from a midPoint error.
"""

import json

from src.config import config
from src.modules.codegen.schema import ConnectorFixLLMResponse, ConnectorFixScriptUpdate
from src.modules.digester.enums import ConfidenceLevel
from src.modules.digester.schemas.metadata import ApiTypeResponse, InfoExtractionResponse, InfoMetadataExtraction
from src.modules.digester.schemas.object_classes import (
    ObjectClassConfidenceAssignment,
    ObjectClassConfidenceAssignmentsResponse,
)
from src.shared.enums import ApiType

SEARCH_CODE = """objectClass("User") {
    search {
        sql {
            builtIn {
                enabled true
            }
        }
    }
}"""

FIXED_SEARCH_CODE = """objectClass("User") {
    search {
        sql {
            builtIn {
                enabled true
                where { e ->
                    e.col("username").ne(null)
                }
            }
        }
    }
}"""

LLM_REPLIES = {
    InfoExtractionResponse: InfoExtractionResponse(
        info_metadata=InfoMetadataExtraction(name="HR database", database_name="hr")
    ),
    ApiTypeResponse: ApiTypeResponse(api_type=[ApiType.SQL]),
    ObjectClassConfidenceAssignmentsResponse: ObjectClassConfidenceAssignmentsResponse(
        object_classes=[ObjectClassConfidenceAssignment(name="User", confidence=ConfidenceLevel.HIGH)]
    ),
    "Generate the requested search artifact": SEARCH_CODE,
    "You are a Groovy cleanup assistant": SEARCH_CODE,
    ConnectorFixLLMResponse: ConnectorFixLLMResponse(
        fixed_scripts=[
            ConnectorFixScriptUpdate(
                operation_key="userSearchAll", code=FIXED_SEARCH_CODE, reason="Skip rows without a username."
            )
        ]
    ),
}


def _users_table_export() -> bytes:
    """A conndev SQL-table export of the ``users`` table, as midPoint uploads it."""
    table = {
        "catalog": "hr",
        "schema": "public",
        "name": "users",
        "tableType": "TABLE",
        "columns": [
            {"name": "id", "typeName": "int4", "nullable": False, "primaryKey": True},
            {"name": "username", "typeName": "varchar", "nullable": False, "primaryKey": False},
            {"name": "email", "typeName": "varchar", "nullable": True, "primaryKey": False},
        ],
    }
    return json.dumps(
        {
            "catalog": "hr",
            "schema": "public",
            "name": "users",
            "tableType": "TABLE",
            "tableContent": json.dumps(table),
            "uid": "hr.public.users",
        }
    ).encode()


def test_sql_connector_workflow(application) -> None:
    application.fake_llm.replies = LLM_REPLIES
    session_id = application.create_session()
    application.upload_documentation(session_id, "conndev_users.json", _users_table_export(), "application/json")

    metadata = application.run_job(f"/digester/{session_id}/metadata")["infoMetadata"]
    assert metadata["apiType"] == ["sql"]
    assert metadata["sqlAvailability"] == {"databaseName": "hr"}

    object_classes = application.run_job(f"/digester/{session_id}/classes")["objectClasses"]
    assert [(item["name"], item["confidence"]) for item in object_classes] == [("User", "high")]

    attributes = application.run_job(f"/digester/{session_id}/classes/User/attributes")["attributes"]
    assert sorted(attributes) == ["email", "id", "username"]
    assert attributes["id"]["primaryKey"] is True

    search = application.run_job(f"/codegen/{session_id}/classes/User/search/all")
    assert search == {"code": SEARCH_CODE, "format": "GROOVY"}

    fix = application.run_job(
        f"/codegen/{session_id}/classes/User/fix",
        json_body={"midpointErrors": ["Search returned users without a username"]},
    )
    assert [script["code"] for script in fix["scripts"]] == [FIXED_SEARCH_CODE]
    assert [change["operationKey"] for change in fix["changedOperations"]] == ["userSearchAll"]
    assert fix["rejectedScripts"] == []
    assert application.fake_llm.unused_replies() == []


def test_llm_outage_fails_the_job_with_a_visible_error(application, monkeypatch) -> None:
    monkeypatch.setattr(config.llm, "transient_retry_base_delay_seconds", 0)
    monkeypatch.setattr(config.digester, "chunk_llm_retry_base_delay_seconds", 0)
    session_id = application.create_session()
    application.upload_documentation(session_id, "conndev_users.json", _users_table_export(), "application/json")

    application.fake_llm.unavailable = True
    errors = application.run_failing_job(f"/digester/{session_id}/metadata")
    assert len(errors) == 1
    assert "language model service is currently unreachable" in errors[0]
