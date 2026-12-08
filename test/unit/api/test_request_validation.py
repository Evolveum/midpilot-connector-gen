# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Contract of request validation: invalid requests get 422, every request midPoint sends passes."""

import logging
from typing import Any, Iterator
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi.responses import JSONResponse
from fastapi.routing import RouteContext, iter_route_contexts
from fastapi.testclient import TestClient

from src.app import create_api
from src.core.db import get_db
from src.jobs.payload import build_execution_payload, deserialize_call, job_input_reference
from src.modules.discovery.service import discover_candidate_links
from src.modules.scrape.schema import ScrapeRequest
from src.modules.scrape.service import fetch_relevant_documentation

SESSION = str(uuid4())
VALUE = "rejected-value"

PATH_VALUES = {
    "{session_id}": SESSION,
    "{documentation_id}": str(uuid4()),
    "{object_class}": "User",
    "{objectClass}": "User",
    "{relation_name}": "user_to_group",
    "{intent}": "all",
}

# Overrides of digester results and the documentation import have no strict body yet.
TOLERANT_BODIES = {
    "/api/v1/session/{session_id}/documentation/{documentation_id}",
    "/api/v1/digester/{session_id}/classes",
    "/api/v1/digester/{session_id}/classes/{object_class}",
    "/api/v1/digester/{session_id}/classes/{object_class}/attributes",
    "/api/v1/digester/{session_id}/classes/{object_class}/endpoints",
    "/api/v1/digester/{session_id}/relations",
    "/api/v1/digester/{session_id}/connectivity-endpoint",
    "/api/v1/digester/{session_id}/metadata",
}


async def _accepted(**_: Any) -> JSONResponse:
    return JSONResponse({"accepted": True})


def _api_routes(app: Any) -> list[RouteContext]:
    return [route for route in iter_route_contexts(app.routes) if (route.path or "").startswith("/api/v1")]


def _url(path: str) -> str:
    for placeholder, value in PATH_VALUES.items():
        path = path.replace(placeholder, value)
    return path


@pytest.fixture(scope="module")
def app() -> Any:
    """The real application with every handler replaced, so only the request validation runs."""
    app = create_api()
    app.dependency_overrides[get_db] = lambda: MagicMock()
    for route in _api_routes(app):
        route.dependant.call = _accepted
    return app


@pytest.fixture(scope="module")
def client(app: Any) -> TestClient:
    return TestClient(app)


# --- What midPoint 4.11.0, 4.11.1 and 4.12-M1 send (RestBackend, ConnectorDevelopmentBackend) ---

REPAIR_CONTEXT = {"currentScript": "", "midpointErrors": [], "preferredEndpoints": []}
REPAIR_WITH_ENDPOINT = {
    "currentScript": "objectClass('User') {}",
    "midpointErrors": ["Search failed"],
    "preferredEndpoints": [{"method": "get", "path": "/users"}],
}
CLASS_JOB = {"skipCache": "true", "apiType": "rest"}

MIDPOINT_JOBS: list[tuple[str, dict[str, str], Any]] = [
    (
        "discovery/{session_id}/discovery",
        {"skipCache": "true"},
        {"applicationName": "Example", "applicationVersion": "1.0", "llmGeneratedSearchQuery": False},
    ),
    (
        "scrape/{session_id}/scrape",
        {"skipCache": "true"},
        {
            "starterLinks": ["https://docs.example.com/api", " HTTP://example.com"],
            "applicationName": "Example",
            "applicationVersion": "latest",
            "trustedDomains": ["docs.example.com", "example.com"],
            "maxScraperIterations": 2,
            "runParts": "all",
            "scraperUrlSelectMethod": "current-except",
            "returnFulltext": True,
        },
    ),
    # midPoint skips links it cannot parse, so the list can be empty.
    ("scrape/{session_id}/scrape", {}, {"starterLinks": [], "applicationName": "Example"}),
    ("digester/{session_id}/classes", {**CLASS_JOB, "intent": "management"}, None),
    ("digester/{session_id}/classes/{object_class}/attributes", CLASS_JOB, None),
    ("digester/{session_id}/classes/{object_class}/endpoints", CLASS_JOB, None),
    ("digester/{session_id}/relations", {"skipCache": "true"}, None),
    ("digester/{session_id}/connectivity-endpoint", {"skipCache": "true"}, None),
    ("digester/{session_id}/auth", {"skipCache": "true"}, None),
    ("digester/{session_id}/metadata", {"skipCache": "true"}, None),
    (
        "codegen/{session_id}/authorization",
        CLASS_JOB,
        {**REPAIR_CONTEXT, "preferredAuthorizations": [{"name": "Basic", "type": "basic", "quirks": ""}]},
    ),
    ("codegen/{session_id}/classes/{object_class}/native-schema", CLASS_JOB, REPAIR_CONTEXT),
    # An endpoint without an operation is sent with a null method; native schema never used it.
    (
        "codegen/{session_id}/classes/{object_class}/native-schema",
        CLASS_JOB,
        {**REPAIR_CONTEXT, "preferredEndpoints": [{"method": None, "path": "/users"}]},
    ),
    ("codegen/{session_id}/classes/{object_class}/search/{intent}", CLASS_JOB, REPAIR_WITH_ENDPOINT),
    ("codegen/{session_id}/classes/{object_class}/create", CLASS_JOB, REPAIR_CONTEXT),
    ("codegen/{session_id}/classes/{object_class}/update", CLASS_JOB, REPAIR_WITH_ENDPOINT),
    ("codegen/{session_id}/classes/{object_class}/delete", CLASS_JOB, REPAIR_WITH_ENDPOINT),
    ("codegen/{session_id}/relations/{relation_name}", {"skipCache": "true"}, REPAIR_WITH_ENDPOINT),
    (
        "codegen/{session_id}/classes/{objectClass}/fix",
        CLASS_JOB,
        {"midpointErrors": ["Search failed"], "scripts": [{"operationKey": "userCreate", "code": "create {}"}]},
    ),
]


@pytest.mark.parametrize(("path", "params", "body"), MIDPOINT_JOBS)
def test_every_job_request_of_midpoint_is_accepted(client: TestClient, path: str, params: Any, body: Any) -> None:
    url = f"/api/v1/{_url(path)}"

    started = client.post(url, params=params, json=body) if body is not None else client.post(url, params=params)
    polled = client.get(url, params={"jobId": str(uuid4())})

    assert (started.status_code, polled.status_code) == (200, 200), started.text + polled.text


@pytest.mark.parametrize("method", ["get", "head", "put", "post", "patch"])
def test_every_preferred_method_of_midpoint_is_accepted(client: TestClient, method: str) -> None:
    body = {**REPAIR_CONTEXT, "preferredEndpoints": [{"method": method, "path": "/users"}]}

    assert client.post(f"/api/v1/codegen/{SESSION}/classes/User/update", json=body).status_code == 200


# --- Unknown input ---


def test_every_route_rejects_an_unknown_query_parameter(app: Any, client: TestClient) -> None:
    expected = {"type": "extra_forbidden", "loc": ["query", "unexpected"], "msg": "Extra inputs are not permitted"}
    accepted = []
    checked = 0
    for route in _api_routes(app):
        for method in route.methods or ():
            checked += 1
            response = client.request(method, _url(route.path or ""), params={"unexpected": VALUE})
            rejected = response.status_code == 422 and (method == "HEAD" or response.json()["detail"] == [expected])
            if not rejected:
                accepted.append(f"{method} {route.path}: {response.status_code} {response.text}")

    assert checked > 60
    assert accepted == []


def _closed_objects(schema: Any, components: dict[str, Any], seen: set[str]) -> Iterator[tuple[str, bool]]:
    """Yield every object schema a body can contain and whether it rejects unknown fields."""
    if isinstance(schema, list):
        for item in schema:
            yield from _closed_objects(item, components, seen)
        return
    if not isinstance(schema, dict) or schema.get("deprecated"):
        return
    reference = schema.get("$ref")
    if reference and reference not in seen:
        seen.add(reference)
        yield from _closed_objects(components[reference.rsplit("/", 1)[-1]], components, seen)
    if schema.get("type") == "object":
        yield schema.get("title", "?"), schema.get("additionalProperties") is False
    for key in ("anyOf", "allOf", "oneOf", "items"):
        yield from _closed_objects(schema.get(key), components, seen)
    yield from _closed_objects(list(schema.get("properties", {}).values()), components, seen)


def test_every_json_body_forbids_unknown_fields(app: Any) -> None:
    spec = app.openapi()
    open_objects = []
    checked = 0
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            content = operation.get("requestBody", {}).get("content", {})
            if "application/json" not in content or path in TOLERANT_BODIES:
                continue
            for title, closed in _closed_objects(
                content["application/json"]["schema"], spec["components"]["schemas"], set()
            ):
                checked += 1
                if not closed:
                    open_objects.append(f"{method.upper()} {path}: {title}")

    assert checked > 0
    assert open_objects == []


def test_unknown_multipart_part_is_rejected(client: TestClient) -> None:
    url = f"/api/v1/session/{SESSION}/documentation/{uuid4()}"
    files = {"documentation": ("spec.yml", b"openapi: 3.0.0", "application/yaml")}

    assert client.post(url, files=files).status_code == 200

    response = client.post(url, files=files, data={"unexpected": VALUE})
    assert response.status_code == 422
    assert response.json()["detail"] == [
        {"type": "extra_forbidden", "loc": ["body", "unexpected"], "msg": "Extra inputs are not permitted"}
    ]


# --- Invalid values ---

SCRAPE = {"starterLinks": ["https://example.com"], "applicationName": "Example"}
AUTHORIZATION = {"name": "Basic", "type": "basic"}


@pytest.mark.parametrize(
    ("path", "body", "location", "error_type"),
    [
        ("scrape/{session_id}/scrape", {**SCRAPE, "x": VALUE}, ["x"], "extra_forbidden"),
        ("scrape/{session_id}/scrape", {"starterLinks": [VALUE]}, ["starterLinks", 0], "string_pattern_mismatch"),
        ("scrape/{session_id}/scrape", {"starterLinks": ["https://a.b"]}, ["applicationName"], "missing"),
        ("scrape/{session_id}/scrape", {**SCRAPE, "maxScraperIterations": VALUE}, None, "int_parsing"),
        ("discovery/{session_id}/discovery", {"applicationName": [VALUE]}, ["applicationName"], "string_type"),
        (
            "discovery/{session_id}/discovery",
            {"applicationName": "A", "maxCandidateLinks": 101},
            ["maxCandidateLinks"],
            "less_than_equal",
        ),
        (
            "discovery/{session_id}/discovery",
            {"applicationName": "A", "maxResultsPerQuery": 0},
            ["maxResultsPerQuery"],
            "greater_than_equal",
        ),
        (
            "codegen/{session_id}/classes/{object_class}/create",
            {"preferredEndpoints": [{"method": "FETCH", "path": "/users"}]},
            ["preferredEndpoints", 0, "method"],
            "value_error",
        ),
        (
            "codegen/{session_id}/authorization",
            {"preferredAuthorizations": [{**AUTHORIZATION, "x": VALUE}]},
            ["preferredAuthorizations", 0, "x"],
            "extra_forbidden",
        ),
        ("codegen/{session_id}/classes/{objectClass}/fix", {"scripts": [VALUE]}, ["midpointErrors"], "missing"),
    ],
)
def test_invalid_body_is_rejected_without_returning_its_values(
    client: TestClient, caplog: pytest.LogCaptureFixture, path: str, body: Any, location: Any, error_type: str
) -> None:
    with caplog.at_level(logging.WARNING):
        response = client.post(f"/api/v1/{_url(path)}", json=body)

    assert response.status_code == 422
    detail = response.json()["detail"]
    assert any(
        error["type"] == error_type and (location is None or error["loc"] == ["body", *location]) for error in detail
    ), detail
    assert all(set(error) == {"type", "loc", "msg"} for error in detail)
    assert VALUE not in response.text
    assert VALUE not in caplog.text
    assert f"({error_type})" in caplog.text


def test_invalid_connector_code_is_rejected_without_returning_the_code(client: TestClient) -> None:
    response = client.put(
        f"/api/v1/codegen/{SESSION}/authorization", json={"code": f"objectClass('{VALUE}') {{ (((", "format": "groovy"}
    )

    assert response.status_code == 422
    assert [error["loc"] for error in response.json()["detail"]] == [["body", "format"]]
    assert VALUE not in response.text


@pytest.mark.parametrize("params", [{"skipCache": "maybe"}, {"apiType": "soap"}, {"intent": "everything"}])
def test_invalid_query_value_is_rejected(client: TestClient, params: dict[str, str]) -> None:
    assert client.post(f"/api/v1/digester/{SESSION}/classes", params=params).status_code == 422


@pytest.mark.parametrize(("offset", "status"), [(-1, 422), (0, 200), (2**31 - 1, 200), (2**31, 422)])
def test_documentation_offset_has_a_range(client: TestClient, offset: int, status: int) -> None:
    url = f"/api/v1/digester/{SESSION}/classes/User/documentation"

    assert client.get(url, params={"offset": offset}).status_code == status


@pytest.mark.parametrize(
    ("name", "status"),
    [
        ("User", 200),
        ("Service%20Account", 200),
        ("dbo.users", 200),
        ("Skupina%20%C4%BEud%C3%AD", 200),
        ("a" * 200, 200),
        ("a" * 201, 422),
        ("%20", 422),
        ("User%00", 422),
        ("User%0A", 422),
    ],
)
def test_entity_name_in_the_path_is_validated(client: TestClient, name: str, status: int) -> None:
    assert client.get(f"/api/v1/digester/{SESSION}/classes/{name}/attributes").status_code == status
    assert client.get(f"/api/v1/codegen/{SESSION}/classes/{name}/fix").status_code == status
    assert client.get(f"/api/v1/codegen/{SESSION}/relations/{name}").status_code == status


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_json_body_needs_a_json_content_type(client: TestClient, content_type: str | None) -> None:
    headers = {"Content-Type": content_type} if content_type else {}
    body = b'{"starterLinks": ["https://example.com"], "applicationName": "Example"}'

    response = client.post(f"/api/v1/scrape/{SESSION}/scrape", content=body, headers=headers)

    assert response.status_code == 422


# --- Data of earlier releases ---


@pytest.mark.parametrize(
    ("worker", "job_input", "field", "value"),
    [
        (
            discover_candidate_links,
            {"applicationName": "Example", "maxCandidateLinks": 5000, "maxFilterLlmCalls": 0},
            "max_candidate_links",
            5000,
        ),
        (
            fetch_relevant_documentation,
            {"starterLinks": ["docs.example.com"], "applicationName": "Example"},
            "starter_links",
            ["docs.example.com"],
        ),
    ],
)
def test_job_queued_by_an_earlier_release_stays_readable(worker: Any, job_input: Any, field: str, value: Any) -> None:
    """A job keeps its input when the limits of the HTTP request get stricter."""
    payload = build_execution_payload(
        worker=worker,
        worker_args=(job_input_reference(), uuid4()),
        worker_kwargs={},
        dynamic_input_provider=None,
        session_result_key="output",
    )

    args, _ = deserialize_call(worker, payload["args"], payload["kwargs"], job_input=job_input)

    assert getattr(args[0], field) == value


def test_ignored_scrape_fields_do_not_change_the_job_input() -> None:
    midpoint_body = next(body for path, _, body in MIDPOINT_JOBS if path.startswith("scrape/"))
    used = {key: midpoint_body[key] for key in ("starterLinks", "applicationName", "applicationVersion")}

    assert ScrapeRequest.model_validate(midpoint_body).model_dump(by_alias=True) == {**used, "skipCache": False}
