# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import os
from collections.abc import Iterator

import pytest

os.environ["AUTH__MODE"] = "dev"


@pytest.fixture(autouse=True, scope="session")
def parse_each_groovy_script_once() -> Iterator[None]:
    """Parse each distinct Groovy script once per test run.

    groovy-parser needs up to half a second for one script, and many tests validate the same
    fixture scripts. The outcome, a rejection included, depends only on the code, so it is kept.
    """
    from src.modules.codegen.utils import groovy_validation

    parse = groovy_validation._parse_groovy_code
    outcomes: dict[str, Exception | None] = {}

    def parse_once(code: str) -> None:
        if code not in outcomes:
            try:
                parse(code)
                outcomes[code] = None
            except Exception as exc:
                outcomes[code] = exc
        error = outcomes[code]
        if error is not None:
            raise error.with_traceback(None)

    with pytest.MonkeyPatch.context() as monkeypatch:
        monkeypatch.setattr(groovy_validation, "_parse_groovy_code", parse_once)
        yield
