# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

from typing import Annotated, Any, Optional

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, TypeAdapter
from pydantic.alias_generators import to_camel


class CamelCaseModel(BaseModel):
    """
    Base for models that expose camelCase field aliases.

    Accepts both snake_case field names and camelCase aliases on input and
    serializes to camelCase when dumped with ``by_alias=True``. Explicit
    per-field aliases keep precedence over the generated ones.
    """

    model_config = ConfigDict(populate_by_name=True, alias_generator=to_camel)


class StrictRequestModel(CamelCaseModel):
    """
    Base for HTTP request bodies: unknown fields are rejected.

    Use it only at the HTTP boundary. Models that also read stored data, job inputs or
    LLM output stay tolerant, so that data written by an earlier release remains readable.
    """

    model_config = ConfigDict(extra="forbid")


class StrictResponseModel(CamelCaseModel):
    """
    Base for response bodies built only for the HTTP response: unknown fields are rejected.

    A handler that returns a dictionary with a key the model does not declare then fails,
    instead of FastAPI dropping the key without notice.
    """

    model_config = ConfigDict(extra="forbid")


def _non_blank_text(value: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError("cannot be empty")
    return stripped


def _blank_text_as_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    return value.strip() or None


def _none_as_empty_list(value: Any) -> Any:
    return [] if value is None else value


NonBlankText = Annotated[str, AfterValidator(_non_blank_text)]
"""Text without surrounding whitespace. Blank text is rejected."""

OptionalText = Annotated[Optional[str], AfterValidator(_blank_text_as_none)]
"""Text without surrounding whitespace. Blank text becomes ``None``."""

NoneAsEmptyList = BeforeValidator(_none_as_empty_list)
"""For a list field: ``null`` is read as an empty list."""


def validate_pydantic_object(obj: Any, model: Any) -> Any:
    """
    Check if an object is a valid Pydantic model instance.
    This method is used in two scenarios:
    1. To validate if a single object conforms to a Pydantic model.
    2. To convert and validate any object to a Pydantic model instance.
    inputs:
        obj - object to validate
        model - Pydantic model class
    output:
        Adapted object if valid, else False
    """

    # This is a really ugly design - using try except to validate URL but pydantic does not seem to have a simple validate function
    try:
        validator = TypeAdapter(model)
        return validator.validate_python(obj)
    except Exception:
        return False
