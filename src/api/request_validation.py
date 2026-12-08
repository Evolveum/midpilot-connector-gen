# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Request checks FastAPI does not make by itself.

Body models reject unknown fields through ``StrictRequestModel``. FastAPI silently drops
unknown query parameters and unknown multipart parts, so they are rejected here.
"""

from typing import Any

from fastapi import Path, Request, params
from fastapi.dependencies.utils import get_flat_dependant
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute


def entity_name_path(*, description: str, alias: str | None = None) -> Any:
    """Object class or relation name in a path: not blank and without control characters.

    The name becomes a part of a session data key, which the database limits to 255 characters.
    A function and not an ``Annotated`` type, because FastAPI drops the constraints of the type
    when the parameter default is ``Path(...)``.
    """
    return Path(
        ...,
        alias=alias,
        min_length=1,
        max_length=200,
        pattern=r"^[^\x00-\x1f\x7f]*[^\x00-\x20\x7f][^\x00-\x1f\x7f]*$",
        description=description,
    )


def _unknown(location: str, name: str) -> dict[str, object]:
    return {"type": "extra_forbidden", "loc": (location, name), "msg": "Extra inputs are not permitted"}


async def reject_unknown_parameters(request: Request) -> None:
    """Reject query parameters and multipart parts the matched route does not declare.

    Only the route and its own dependencies count. A dependency of an including router, such
    as the ones in ``create_api``, must not declare query parameters.
    """
    route: APIRoute = request.scope["route"]
    declared = get_flat_dependant(route.dependant)

    query_names = {field.alias for field in declared.query_params}
    errors = [_unknown("query", name) for name in request.query_params if name not in query_names]

    form_names = {field.alias for field in declared.body_params if isinstance(field.field_info, params.Form)}
    if form_names:
        # FastAPI has already parsed the form for the route; this reads the same parsed form.
        errors += [_unknown("body", name) for name in await request.form() if name not in form_names]

    if errors:
        raise RequestValidationError(errors)
