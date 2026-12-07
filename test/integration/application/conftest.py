# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Whole-application tests with fake external services.

The real application runs in ``TestClient``, so the lifespan starts the job worker and
the process pool. Each test gets its own PostgreSQL schema on the server of
``TEST_DATABASE_URL``; the tests are skipped when it is not set.

The LLM is a local OpenAI-compatible HTTP server. Each test gives it canned replies in
``fake_llm.replies``. A key is the production response model, whose format instructions are
in the prompt, or a text that appears only in one kind of prompt. A reply is a model, a text,
or a function that builds the text from the prompt. A prompt that matches no key, or more than one, gets HTTP 400 and the test fails with the start of that prompt. A
test ends by checking that every canned reply was used.

The scim.cloud registry and the web search are external services that are not faked, so
they are switched off.
"""

import asyncio
import functools
import json
import os
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langchain_core.output_parsers import PydanticOutputParser
from pydantic import BaseModel, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from src.app import create_api
from src.config import config
from src.core import db, llm
from src.database.models import Base

_JOB_TIMEOUT_SECONDS = 15.0
_JOB_POLL_SECONDS = 0.05
_PROMPT_EXCERPT_CHARS = 800
_OUTPUT_SCHEMA_MARKER = "Here is the output schema:"

ReplyKey = str | type[BaseModel]
"""A text in the prompt, or the response model whose format instructions are in the prompt."""

Reply = str | BaseModel | Callable[[str], str]
"""A fixed reply, or a function that builds the reply text from the prompt."""


def _prompt_excerpt(prompt: str) -> str:
    """The start of the prompt and, if present, the start of its output schema."""
    excerpt = prompt[:_PROMPT_EXCERPT_CHARS]
    schema_start = prompt.find(_OUTPUT_SCHEMA_MARKER)
    if schema_start >= _PROMPT_EXCERPT_CHARS:
        excerpt += f"\n[...]\n{prompt[schema_start : schema_start + _PROMPT_EXCERPT_CHARS]}"
    return excerpt


@functools.cache
def _format_instructions(model: type[BaseModel]) -> str:
    return PydanticOutputParser(pydantic_object=model).get_format_instructions()


def _key_in_prompt(key: ReplyKey, prompt: str) -> bool:
    if isinstance(key, str):
        return key in prompt
    return _format_instructions(key) in prompt


class FakeLlm:
    """OpenAI-compatible ``/v1/chat/completions`` endpoint that answers with canned replies."""

    def __init__(self) -> None:
        self.replies: dict[ReplyKey, Reply] = {}
        self.used: set[ReplyKey] = set()
        self.unanswered: list[str] = []
        self.calls = 0
        self.unavailable = False
        """When true, every call gets HTTP 503, as from an LLM provider outage."""
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _handler_for(self))
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def reset(self) -> None:
        with self._lock:
            self.replies = {}
            self.used = set()
            self.unanswered = []
            self.calls = 0
            self.unavailable = False

    def unused_replies(self) -> list[ReplyKey]:
        with self._lock:
            return [key for key in self.replies if key not in self.used]

    def answer(self, prompt: str) -> str | None:
        with self._lock:
            self.calls += 1
            matches = [key for key in self.replies if _key_in_prompt(key, prompt)]
            if len(matches) != 1:
                self.unanswered.append(f"matching keys {matches}:\n{_prompt_excerpt(prompt)}")
                return None
            self.used.add(matches[0])
            reply = self.replies[matches[0]]
        if isinstance(reply, BaseModel):
            return reply.model_dump_json(by_alias=True)
        if callable(reply):
            return reply(prompt)
        return reply


def _message_text(message: dict[str, Any]) -> str:
    content = message.get("content")
    if isinstance(content, list):
        return "\n".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
    return str(content or "")


def _handler_for(fake: FakeLlm) -> type[BaseHTTPRequestHandler]:
    class FakeLlmHandler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - name required by BaseHTTPRequestHandler
            length = int(self.headers.get("Content-Length", "0"))
            request = json.loads(self.rfile.read(length) or b"{}")
            prompt = "\n\n".join(_message_text(message) for message in request.get("messages", []))
            if fake.unavailable:
                self._send(503, {"error": {"message": "Service unavailable", "type": "server_error"}})
                return
            reply = fake.answer(prompt)
            if reply is None:
                self._send(400, {"error": {"message": "No canned reply for this prompt", "type": "invalid_request"}})
                return
            self._send(
                200,
                {
                    "id": "chatcmpl-fake",
                    "object": "chat.completion",
                    "created": 0,
                    "model": request.get("model", "fake"),
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
                },
            )

        def _send(self, status: int, body: dict[str, Any]) -> None:
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - BaseHTTPRequestHandler signature
            return

    return FakeLlmHandler


class ApplicationClient:
    """Calls the API like midPoint does and waits for the jobs it starts."""

    def __init__(self, client: TestClient, fake_llm: FakeLlm) -> None:
        self.client = client
        self.fake_llm = fake_llm
        self.base = f"{config.app.api_base_url}/v1"

    def create_session(self) -> str:
        response = self.client.post(f"{self.base}/session")
        assert response.status_code == 201, response.text
        return response.json()["sessionId"]

    def upload_documentation(self, session_id: str, filename: str, content: bytes, content_type: str) -> None:
        response = self.client.post(
            f"{self.base}/session/{session_id}/documentation",
            files={"documentation": (filename, content, content_type)},
        )
        assert response.status_code == 200, response.text
        job_id = response.json()["jobId"]
        self._wait(lambda: self._listed_job(session_id, job_id), f"documentation upload {filename}")

    def run_job(self, path: str, *, json_body: Any = None) -> Any:
        """Start a job with POST on ``path``, wait for it and return its result.

        A status request without ``jobId`` must then return the same job, read through the
        job pointer stored in the session.
        """
        job_id = self._start_job(path, json_body)
        status = self._wait(lambda: self._job_status(path, job_id), path)
        assert self._job_status(path, None) == status
        return status.get("result")

    def run_failing_job(self, path: str) -> list[str]:
        """Start a job with POST on ``path``, check that it fails and return its errors."""
        job_id = self._start_job(path, None)
        status = self._wait_until_ended(lambda: self._job_status(path, job_id))
        assert status["status"] == "failed", status
        return status["errors"]

    def _start_job(self, path: str, json_body: Any) -> str:
        response = self.client.post(f"{self.base}{path}", json=json_body)
        assert response.status_code == 200, response.text
        return response.json()["jobId"]

    def _job_status(self, path: str, job_id: str | None) -> dict[str, Any]:
        params = {"jobId": job_id} if job_id else None
        response = self.client.get(f"{self.base}{path}", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    def _listed_job(self, session_id: str, job_id: str) -> dict[str, Any]:
        response = self.client.get(f"{self.base}/session/{session_id}/jobs")
        assert response.status_code == 200, response.text
        return next(job for job in response.json()["jobs"] if job["jobId"] == job_id)

    def _wait(self, read_status: Any, description: str) -> dict[str, Any]:
        """Wait until the job ends; fail unless it finished without errors and every prompt was answered.

        Some steps record a failed LLM call or invalid output as a job error and still finish,
        so the status alone does not prove that the step worked.
        """
        status = self._wait_until_ended(read_status)
        if status["status"] != "finished" or status.get("errors") or self.fake_llm.unanswered:
            unanswered = "\n---\n".join(self.fake_llm.unanswered) or "none"
            pytest.fail(
                f"Job for {description} ended as {status['status']}: {status.get('errors')}\n"
                f"Prompts without a canned reply:\n{unanswered}"
            )
        return status

    @staticmethod
    def _wait_until_ended(read_status: Any) -> dict[str, Any]:
        deadline = time.monotonic() + _JOB_TIMEOUT_SECONDS
        status = read_status()
        while status["status"] not in ("finished", "failed") and time.monotonic() < deadline:
            time.sleep(_JOB_POLL_SECONDS)
            status = read_status()
        return status


@pytest.fixture(scope="session")
def fake_llm() -> Iterator[FakeLlm]:
    server = FakeLlm()
    server.start()
    try:
        yield server
    finally:
        server.stop()


async def _create_schema(database_url: str, schema: str) -> None:
    engine = create_async_engine(database_url, connect_args={"server_settings": {"search_path": schema}})
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.run_sync(Base.metadata.create_all)
    finally:
        await engine.dispose()


async def _drop_schema(database_url: str, schema: str) -> None:
    engine = create_async_engine(database_url)
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
    finally:
        await engine.dispose()


@pytest.fixture
def application(fake_llm: FakeLlm, monkeypatch: pytest.MonkeyPatch) -> Iterator[ApplicationClient]:
    database_url = os.getenv("TEST_DATABASE_URL")
    if not database_url:
        pytest.skip("TEST_DATABASE_URL is required for the application tests")

    fake_llm.reset()
    schema = f"test_application_{uuid4().hex}"
    asyncio.run(_create_schema(database_url, schema))

    engine = create_async_engine(database_url, connect_args={"server_settings": {"search_path": schema}})
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setitem(db.async_session_maker.kw, "bind", engine)

    monkeypatch.setattr(config.llm, "openai_api_base", fake_llm.base_url)
    monkeypatch.setattr(config.llm, "openai_api_key", SecretStr("fake"))
    monkeypatch.setattr(llm, "_llm_http_client", None)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("no_proxy", "127.0.0.1,localhost")

    monkeypatch.setattr(config.jobs, "enabled", True)
    monkeypatch.setattr(config.jobs, "poll_interval_seconds", _JOB_POLL_SECONDS)
    monkeypatch.setattr(config.jobs, "shutdown_grace_seconds", 1)

    monkeypatch.setattr(config.digester, "scim_cloud_enabled", False)
    monkeypatch.setattr(config.digester, "apitype_scim_web_search_enabled", False)
    monkeypatch.setattr(config.digester, "apitype_rest_web_search_enabled", False)

    try:
        with TestClient(create_api()) as client:
            yield ApplicationClient(client, fake_llm)
    finally:
        asyncio.run(_drop_schema(database_url, schema))
