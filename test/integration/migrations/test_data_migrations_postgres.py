# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Tests of the revisions that change stored data (PostgreSQL).

Each test stores rows in the schema of the previous revision. Then the database is
upgraded and the result is checked. Then it is downgraded and the data is checked
again. A new revision that changes stored data gets a test here in the same style.
"""

from datetime import datetime, timezone
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from src.database.repositories.documentation_repository import DocumentationRepository

S1 = "10000000-0000-4000-8000-000000000001"
S2 = "10000000-0000-4000-8000-000000000002"
D1 = "30000000-0000-4000-8000-000000000001"
D2 = "30000000-0000-4000-8000-000000000002"
C1 = "40000000-0000-4000-8000-000000000001"
C2 = "40000000-0000-4000-8000-000000000002"
C3 = "40000000-0000-4000-8000-000000000003"
C4 = "40000000-0000-4000-8000-000000000004"
C5 = "40000000-0000-4000-8000-000000000005"
SHA = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90"

_SERVED_FIELDS = ("source", "url", "summary", "content", "metadata")
_INTERRUPTED_JOB_ERROR = "Job was interrupted during the durable-worker migration and cannot be resumed."


async def _columns(database, table: str) -> set[str]:
    rows = await database.fetch(
        "SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = :table",
        table=table,
    )
    return {row["column_name"] for row in rows}


async def _by_id(database, query: str, key: str) -> dict[str, dict]:
    return {str(row[key]): row for row in await database.fetch(query)}


@pytest.mark.asyncio
async def test_007_fails_unresumable_jobs_and_fills_scrape_job_ids(migration_database) -> None:
    await migration_database.upgrade("006")
    await migration_database.run_script(
        f"""
        INSERT INTO sessions (session_id) VALUES ('{S1}');
        INSERT INTO jobs (job_id, session_id, job_type, status, input, result, errors, normalized_input,
                          started_at, finished_at) VALUES
            ('20000000-0000-4000-8000-000000000001', '{S1}', 'digester.getAuth', 'queued',
             '{{"relevantDocumentationsCount": 1}}', NULL, NULL, '{{}}', NULL, NULL),
            ('20000000-0000-4000-8000-000000000002', '{S1}', 'codegen.getSearch', 'running',
             '{{"objectClass": "User"}}', NULL, '{{"Chunk 1 of 3 failed"}}', '{{"sha256": "{SHA}"}}',
             '2026-06-01 10:00:00+00', NULL),
            ('20000000-0000-4000-8000-000000000003', '{S1}', 'discovery.getCandidateLinks', 'finished',
             '{{"applicationName": "Example Tracker"}}', '{{"candidateLinks": []}}', NULL, '{{}}',
             '2026-06-01 09:00:00+00', '2026-06-01 09:02:00+00');
        INSERT INTO documentation_items (chunk_id, session_id, doc_id, source, url, content, scrape_job_ids) VALUES
            ('{C1}', '{S1}', '{D1}', 'scraper', 'https://docs.example-tracker.test/api/', 'Users API', NULL),
            ('{C2}', '{S1}', '{D1}', 'scraper', 'https://docs.example-tracker.test/api/', 'Groups API',
             '["20000000-0000-4000-8000-000000000003"]');
        """
    )

    await migration_database.upgrade("007")

    jobs = await _by_id(
        migration_database,
        "SELECT job_id, status, errors, finished_at, attempt_count, max_attempts, execution_payload FROM jobs",
        "job_id",
    )
    queued, running, finished = (jobs[f"20000000-0000-4000-8000-00000000000{n}"] for n in (1, 2, 3))
    assert queued["status"] == "failed" and queued["finished_at"] is not None
    assert queued["errors"] == [_INTERRUPTED_JOB_ERROR]
    assert running["status"] == "failed"
    assert running["errors"] == ["Chunk 1 of 3 failed", _INTERRUPTED_JOB_ERROR]
    assert finished["status"] == "finished" and finished["errors"] is None
    assert all(job["attempt_count"] == 0 and job["max_attempts"] == 3 for job in jobs.values())
    assert all(job["execution_payload"] is None for job in jobs.values())

    chunks = await _by_id(migration_database, "SELECT chunk_id, scrape_job_ids FROM documentation_items", "chunk_id")
    assert chunks[C1]["scrape_job_ids"] == []
    assert chunks[C2]["scrape_job_ids"] == ["20000000-0000-4000-8000-000000000003"]

    await migration_database.downgrade("006")

    # The failed jobs stay failed. This repair cannot be undone. All other data is kept.
    statuses = await _by_id(migration_database, "SELECT job_id, status FROM jobs", "job_id")
    assert [row["status"] for row in statuses.values()].count("failed") == 2
    chunks = await _by_id(migration_database, "SELECT chunk_id, scrape_job_ids FROM documentation_items", "chunk_id")
    assert chunks[C2]["scrape_job_ids"] == ["20000000-0000-4000-8000-000000000003"]


@pytest.mark.asyncio
async def test_008_folds_redundant_job_columns_and_repairs_relevant_chunks(migration_database) -> None:
    hashed, unhashed, waiting = (f"20000000-0000-4000-8000-00000000000{n}" for n in (1, 2, 3))
    wrong_doc, foreign_chunk, consistent = (f"50000000-0000-4000-8000-00000000000{n}" for n in (1, 2, 3))
    await migration_database.upgrade("007")
    await migration_database.run_script(
        f"""
        INSERT INTO sessions (session_id) VALUES ('{S1}'), ('{S2}');
        INSERT INTO jobs (job_id, session_id, job_type, status, input, normalized_input, waits_for_documentation,
                          documentation_wait_until, heartbeat_at, execution_payload, started_at, finished_at) VALUES
            ('{hashed}', '{S1}', 'digester.getObjectClass', 'finished', '{{"intent": "management"}}',
             '{{"sha256": "{SHA}"}}', false, NULL, '2026-07-01 10:00:30+00', 'null',
             '2026-07-01 10:00:00+00', '2026-07-01 10:01:00+00'),
            ('{unhashed}', '{S1}', 'documentation.processUpload', 'finished', '{{"filename": "api.json"}}',
             '{{}}', false, NULL, NULL, 'null', '2026-07-01 10:02:00+00', '2026-07-01 10:03:00+00'),
            ('{waiting}', '{S1}', 'digester.getObjectClassSchema', 'queued', '{{"objectClass": "User"}}',
             '{{"sha256": "{SHA}"}}', true, '2026-07-01 11:00:00+00', NULL,
             '{{"version": 1, "worker": "src.modules.digester.extractors.attributes:extract_attributes", "args": [], "kwargs": {{}}, "dynamicInputProvider": null, "sessionResultKey": "userAttributesOutput"}}',
             NULL, NULL);
        INSERT INTO job_progress (job_id, stage, message, total_processing, processing_completed) VALUES
            ('{hashed}', 'finished', 'completed', 2, 2),
            ('{unhashed}', 'finished', 'completed', 1, 1);
        INSERT INTO session_data (session_id, key, value) VALUES
            ('{S1}', 'objectClassesJobId', '"{hashed}"'),
            ('{S1}', 'objectClassesOutput', '{{"objectClasses": [{{"name": "User", "relevant": "true"}}]}}'),
            ('{S2}', 'discoveryInput', '{{"applicationName": "Example Tracker"}}');
        INSERT INTO documentation_items (chunk_id, session_id, doc_id, source, content) VALUES
            ('{C1}', '{S1}', '{D1}', 'upload', 'openapi: 3.0.1'),
            ('{C2}', '{S2}', '{D2}', 'upload', 'openapi: 3.0.1');
        INSERT INTO relevant_chunks (id, session_id, doc_id, chunk_id, relevant_sequence, result_key, entity_key) VALUES
            ('{consistent}', '{S1}', '{D1}', '{C1}', '{{}}', 'objectClassesOutput', NULL),
            ('{wrong_doc}', '{S1}', '{D2}', '{C1}', '{{"startSequence": "| id |"}}', 'userAttributesOutput', 'id'),
            ('{foreign_chunk}', '{S1}', '{D2}', '{C2}', '{{}}', 'userAttributesOutput', 'name');
        """
    )
    session_data = await migration_database.fetch("SELECT session_id, key, value FROM session_data ORDER BY key")

    await migration_database.upgrade("008")

    assert {"normalized_input", "waits_for_documentation", "heartbeat_at"}.isdisjoint(
        await _columns(migration_database, "jobs")
    )
    jobs = await _by_id(
        migration_database, "SELECT job_id, normalized_input_hash, documentation_wait_until FROM jobs", "job_id"
    )
    assert jobs[hashed]["normalized_input_hash"] == SHA
    assert jobs[unhashed]["normalized_input_hash"] is None
    assert jobs[waiting]["documentation_wait_until"] is not None

    assert await migration_database.fetch("SELECT session_id, key, value FROM session_data ORDER BY key") == (
        session_data
    )
    progress = await _by_id(migration_database, "SELECT job_id, total_processing FROM job_progress", "job_id")
    assert {job: row["total_processing"] for job, row in progress.items()} == {hashed: 2, unhashed: 1}

    relevant = await _by_id(migration_database, "SELECT id, doc_id FROM relevant_chunks", "id")
    assert set(relevant) == {consistent, wrong_doc}, "a chunk outside the session has no correct document"
    assert str(relevant[wrong_doc]["doc_id"]) == D1, "the document of the stored chunk is used, not the claimed one"

    await migration_database.downgrade("007")

    jobs = await _by_id(
        migration_database, "SELECT job_id, normalized_input, waits_for_documentation FROM jobs", "job_id"
    )
    assert jobs[hashed]["normalized_input"] == {"sha256": SHA}
    assert jobs[unhashed]["normalized_input"] == {}
    assert [job for job, row in jobs.items() if row["waits_for_documentation"]] == [waiting]
    assert await migration_database.fetch("SELECT session_id, key, value FROM session_data ORDER BY key") == (
        session_data
    )


@pytest.mark.asyncio
async def test_009_splits_documents_from_chunks_without_changing_what_the_api_returns(migration_database) -> None:
    await migration_database.upgrade("008")
    await migration_database.run_script(
        f"""
        INSERT INTO sessions (session_id) VALUES ('{S1}'), ('{S2}');
        INSERT INTO documentation_items (chunk_id, session_id, doc_id, source, url, summary, content, metadata,
                                         created_at, scrape_job_ids) VALUES
            ('{C1}', '{S1}', '{D1}', 'scraper', 'https://docs.example-tracker.test/api/v3/users', 'Lists users.',
             '# Users', '{{"content_type": "text/markdown", "chunk_number": 0, "tags": ["REST", "Users"]}}',
             '2026-08-01 09:10:00.500+00', '["20000000-0000-4000-8000-000000000002"]'),
            ('{C2}', '{S1}', '{D1}', 'scraper', 'https://docs.example-tracker.test/api/v3/users', NULL,
             '## Create user', '{{"content_type": "text/markdown", "chunk_number": 1, "tags": ["REST", "Users"]}}',
             '2026-08-01 09:10:00.100+00', '[]'),
            ('{C3}', '{S1}', '{D2}', 'upload', 'upload://openapi-full.json', 'OpenAPI v3 specification.',
             '{{"openapi": "3.0.1"}}',
             '{{"content_type": "application/json", "filename": "openapi-full.json", "chunk_number": 0, "num_endpoints": 24}}',
             '2026-08-01 09:05:00+00', '[]'),
            ('{C4}', '{S1}', NULL, 'scraper', 'https://docs.example-tracker.test/admin/scim/', NULL,
             'SCIM 2.0 is available under /scim/v2.', '{{"category": "guide"}}', '2026-08-01 09:15:00+00', '[]'),
            ('{C5}', '{S2}', '{D2}', 'upload', 'upload://openapi-full.json', 'OpenAPI v3 specification.',
             '{{"openapi": "3.0.1"}}',
             '{{"content_type": "application/json", "filename": "openapi-full.json", "chunk_number": 0}}',
             '2026-08-02 14:05:10+00', '[]');
        INSERT INTO relevant_chunks (id, session_id, doc_id, chunk_id, relevant_sequence, result_key, entity_key) VALUES
            ('50000000-0000-4000-8000-000000000001', '{S1}', '{D1}', '{C1}',
             '{{"startSequence": "# Users", "endSequence": "| login |"}}', 'userAttributesOutput', 'login');
        """
    )
    flat_rows = await migration_database.fetch(
        "SELECT chunk_id, doc_id, source, url, summary, content, metadata FROM documentation_items"
    )

    await migration_database.upgrade("009")

    documents = await migration_database.fetch(
        "SELECT session_id, doc_id, source, url, filename, content_type, created_at FROM documents"
    )
    assert len(documents) == 4, "expected two documents and one new document for the orphan chunk in S1, one copy in S2"
    by_key = {(str(row["session_id"]), str(row["doc_id"])): row for row in documents}
    users = by_key[(S1, D1)]
    assert (users["source"], users["url"], users["filename"], users["content_type"]) == (
        "scraper",
        "https://docs.example-tracker.test/api/v3/users",
        None,
        "text/markdown",
    )
    assert users["created_at"] == datetime(2026, 8, 1, 9, 10, 0, 100000, tzinfo=timezone.utc), (
        "the time of the earliest chunk is used"
    )
    assert by_key[(S1, D2)]["filename"] == by_key[(S2, D2)]["filename"] == "openapi-full.json"

    chunks = await _by_id(
        migration_database, "SELECT chunk_id, doc_id, chunk_number, metadata FROM documentation_chunks", "chunk_id"
    )
    assert {chunk: row["chunk_number"] for chunk, row in chunks.items()} == {C1: 0, C2: 1, C3: 0, C4: None, C5: 0}
    assert chunks[C1]["metadata"] == {"tags": ["REST", "Users"]}
    assert chunks[C3]["metadata"] == {"num_endpoints": 24}
    orphan_document = by_key[(S1, str(chunks[C4]["doc_id"]))]
    assert (orphan_document["source"], orphan_document["url"]) == (
        "scraper",
        "https://docs.example-tracker.test/admin/scim/",
    )
    assert await migration_database.fetch_value("SELECT count(*) FROM relevant_chunks") == 1

    # Each chunk is returned by the API exactly as before the split.
    await migration_database.upgrade("head")
    await migration_database.check()
    await migration_database.assert_application_reads_all_data()
    served = {}
    async with async_sessionmaker(migration_database.engine)() as db:
        for session_id in (S1, S2):
            for item in await DocumentationRepository(db).get_documentation_items_by_session(UUID(session_id)):
                served[item["chunkId"]] = item
    for original in flat_rows:
        item = served[str(original["chunk_id"])]
        assert {key: item[key] for key in _SERVED_FIELDS} == {key: original[key] for key in _SERVED_FIELDS}

    await migration_database.downgrade("008")

    restored = await _by_id(
        migration_database,
        "SELECT chunk_id, doc_id, source, url, summary, content, metadata FROM documentation_items",
        "chunk_id",
    )
    for original in flat_rows:
        expected = dict(original)
        if str(original["chunk_id"]) == C4:
            # The chunk without a document keeps the new document id.
            expected["doc_id"] = chunks[C4]["doc_id"]
        assert restored[str(original["chunk_id"])] == expected
    assert await migration_database.fetch_value("SELECT to_regclass('public.documents')") is None
