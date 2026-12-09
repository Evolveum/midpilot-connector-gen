# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Every success response is checked against its schema, and no schema leaves room for unknown content."""

import logging
from typing import Any, Iterator, Optional

import pytest
from fastapi import FastAPI, Response
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from src.api.exception_handlers import register_exception_handlers
from src.api.response_validation import ResponseValidationMiddleware
from src.app import create_api
from src.core.schema import StrictResponseModel

SECRET = "value-that-must-not-reach-the-log"

# Their content has no fixed schema: SCIM data of the application, metadata of a documentation
# chunk and the default value of a SQL column.
FREE_FORM_FIELDS = {"scimContext", "metadata", "defaultValue"}


class Inner(BaseModel):
    count: int = Field(ge=0)


class Tolerant(BaseModel):
    """Like the models shared with LLM output: unknown fields are kept, not rejected."""

    model_config = ConfigDict(extra="allow")

    name: str
    inner: Optional[Inner] = None


class Acknowledgement(StrictResponseModel):
    message: str


@pytest.fixture
def client() -> TestClient:
    app = FastAPI()
    register_exception_handlers(app)
    app.add_middleware(ResponseValidationMiddleware)

    @app.api_route("/valid", methods=["GET", "HEAD"], response_model=Tolerant)
    async def valid() -> Tolerant:
        return Tolerant(name="ok", inner=Inner(count=1))

    @app.get("/unknown-field", response_model=Tolerant)
    async def unknown_field() -> Tolerant:
        return Tolerant(name="ok", secret=SECRET)

    @app.get("/wrong-type", response_model=Tolerant)
    async def wrong_type() -> Tolerant:
        wrong: Any = ["not", "text", SECRET]
        return Tolerant.model_construct(name=wrong)

    @app.get("/out-of-range", response_model=Tolerant)
    async def out_of_range() -> Tolerant:
        return Tolerant(name="ok", inner=Inner.model_construct(count=-1))

    @app.get("/unknown-key", response_model=Acknowledgement)
    async def unknown_key() -> dict[str, Any]:
        return {"message": "done", "secret": SECRET}

    @app.get("/no-content", status_code=204, response_model=None)
    async def no_content() -> Response:
        return Response(status_code=204)

    @app.get("/not-found", response_model=Tolerant)
    async def not_found() -> Response:
        return Response(status_code=404, content=b'{"detail": "missing"}', media_type="application/json")

    return TestClient(app)


def test_valid_response_is_sent_unchanged(client: TestClient) -> None:
    response = client.get("/valid")

    assert response.status_code == 200
    assert response.json() == {"name": "ok", "inner": {"count": 1}}
    assert client.head("/valid").status_code == 200


@pytest.mark.parametrize(
    ("path", "error"),
    [
        ("/unknown-field", "secret (extra_forbidden)"),
        ("/wrong-type", "name (string_type)"),
        ("/out-of-range", "inner.count (greater_than_equal)"),
        ("/unknown-key", "secret (extra_forbidden)"),
    ],
    ids=["unknown-field", "wrong-type", "out-of-range", "unknown-key-in-returned-dict"],
)
# Pydantic warns when it serializes a value of the wrong type. Here that is the point of the test.
@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")
def test_invalid_response_is_replaced_by_a_generic_error(
    client: TestClient, caplog: pytest.LogCaptureFixture, path: str, error: str
) -> None:
    with caplog.at_level(logging.ERROR):
        response = client.get(path)

    assert response.status_code == 500
    assert response.json() == {"error": {"code": "internal_error", "message": "Internal server error"}}
    assert SECRET not in response.text
    logged = "\n".join(record.getMessage() for record in caplog.records)
    assert f"[Api:Validation] Invalid response of GET {path}" in logged
    assert error in logged
    assert SECRET not in logged


def test_the_application_checks_its_responses() -> None:
    assert ResponseValidationMiddleware in [middleware.cls for middleware in create_api().user_middleware]


def test_responses_without_a_checked_body_pass(client: TestClient) -> None:
    assert client.get("/no-content").status_code == 204
    assert client.get("/not-found").status_code == 404


def _open_parts(schema: Any, components: dict[str, Any], seen: set[str], where: str) -> Iterator[str]:
    """Yield every place of a response schema that accepts content the schema does not describe."""
    if isinstance(schema, list):
        for item in schema:
            yield from _open_parts(item, components, seen, where)
        return
    if not isinstance(schema, dict):
        return
    if schema == {}:
        yield where
        return
    reference = schema.get("$ref")
    if reference:
        if reference not in seen:
            seen.add(reference)
            name = reference.rsplit("/", 1)[-1]
            yield from _open_parts(components[name], components, seen, name)
        return
    map_values = schema.get("additionalProperties")
    if schema.get("type") == "object" and (map_values is True or (not schema.get("properties") and not map_values)):
        yield where
    for key in ("anyOf", "allOf", "oneOf", "items"):
        yield from _open_parts(schema.get(key), components, seen, where)
    if isinstance(map_values, dict):
        yield from _open_parts(map_values, components, seen, f"{where}[*]")
    for name, field in schema.get("properties", {}).items():
        if name not in FREE_FORM_FIELDS:
            yield from _open_parts(field, components, seen, f"{where}.{name}")


def test_every_success_response_has_a_closed_schema() -> None:
    spec = create_api().openapi()
    components = spec["components"]["schemas"]
    missing, open_parts = [], []
    checked = 0
    for path, operations in spec["paths"].items():
        for method, operation in operations.items():
            for status, response in operation["responses"].items():
                if not status.startswith("2") or method == "head":
                    continue
                content = response.get("content", {}).get("application/json")
                if content is None:
                    missing.append(f"{method.upper()} {path} {status}")
                    continue
                checked += 1
                where = f"{method.upper()} {path}"
                open_parts += [f"{where}: {part}" for part in _open_parts(content["schema"], components, set(), "body")]

    assert checked > 0
    assert missing == []
    assert open_parts == []
