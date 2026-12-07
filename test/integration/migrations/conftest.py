# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Scratch PostgreSQL databases for the migration tests.

Each test gets its own new database on the server of ``TEST_DATABASE_URL``. The
database is deleted at the end of the test. The database named in
``TEST_DATABASE_URL`` is never changed. The role in ``TEST_DATABASE_URL`` needs the
``CREATEDB`` privilege.

The migrations are run through ``alembic/env.py``, in the same way as in a
deployment. The target database is passed in ``DATABASE__URL``.
"""

import asyncio
import os
from pathlib import Path
from typing import Any, AsyncIterator
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import URL, func, make_url, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from alembic import command
from src.database.models import Base, DocumentationChunk, Job, RelevantChunk, Session, SessionData
from src.database.repositories.documentation_repository import DocumentationRepository
from src.database.repositories.job_repository import JobRepository
from src.database.repositories.relevant_chunk_repository import RelevantChunkRepository
from src.database.repositories.session_repository import SessionRepository

ALEMBIC_DIRECTORY = Path(__file__).resolve().parents[3] / "alembic"
DATASET_DIRECTORY = Path(__file__).resolve().parent / "datasets"

# For each release with new revisions: the revision it ships and a dataset in the shape
# of its data. Upgrades must work from every published release. The older datasets are
# therefore kept. A release without new revisions gets no entry. It has the same schema
# and data shape as the entry before it. For example, 1.0.1 and 1.0.2 are covered by
# 1.0.0. The revision of every release is listed in docs/database-migrations.adoc.
RELEASE_DATASETS = {
    "1.0.0": ("009", "release_1_0_0.sql"),
}

_INSUFFICIENT_PRIVILEGE = "42501"
_STREAM_BATCH_SIZE = 500

_SCHEMA_QUERIES = (
    """
    SELECT 'column', table_name, column_name,
           concat_ws(' ', data_type, character_maximum_length, is_nullable, column_default)
    FROM information_schema.columns
    WHERE table_schema = 'public'
    """,
    """
    SELECT 'constraint', c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid)
    FROM pg_constraint AS c
    JOIN pg_namespace AS n ON n.oid = c.connamespace
    WHERE n.nspname = 'public'
    """,
    """
    SELECT 'index', tablename, indexname, indexdef
    FROM pg_indexes
    WHERE schemaname = 'public'
    """,
)

# Each row gets its own digest first. One string of all rows could exceed the 1 GB
# string limit of PostgreSQL on a real database.
_TABLE_DIGEST = """
    SELECT count(*) AS rows, md5(coalesce(string_agg(row_digest, '' ORDER BY row_digest), '')) AS digest
    FROM (SELECT md5(to_jsonb(t)::text) AS row_digest FROM "{table}" AS t) AS digests
"""
# to_jsonb writes timestamps in the session time zone and bytea values in the
# bytea_output format. Both are fixed, so two servers produce the same digest.
_DIGEST_SETTINGS = ("SET LOCAL TIME ZONE 'UTC'", "SET LOCAL bytea_output = 'hex'")


def alembic_config(script_location: Path = ALEMBIC_DIRECTORY) -> Config:
    # No ini file is used. alembic.ini would change the logging setup of the whole test run.
    config = Config()
    config.set_main_option("script_location", str(script_location))
    config.set_main_option("path_separator", "os")
    return config


class MigrationDatabase:
    """A scratch database and the Alembic commands that are run on it."""

    def __init__(self, url: URL, engine: AsyncEngine, script_location: Path = ALEMBIC_DIRECTORY) -> None:
        self.url = url
        self.engine = engine
        self.script_location = script_location
        self._config = alembic_config(script_location)

    def using_scripts(self, script_location: Path) -> "MigrationDatabase":
        """The same database, migrated with another copy of the revision scripts."""
        return MigrationDatabase(self.url, self.engine, script_location)

    def history(self) -> list[str]:
        """Revision ids, from the first one to the latest one."""
        script_directory = ScriptDirectory.from_config(self._config)
        return [script.revision for script in reversed(list(script_directory.walk_revisions()))]

    async def upgrade(self, revision: str = "head") -> None:
        # env.py starts its own event loop, so Alembic is run in a worker thread.
        await asyncio.to_thread(command.upgrade, self._config, revision)

    async def downgrade(self, revision: str) -> None:
        await asyncio.to_thread(command.downgrade, self._config, revision)

    async def check(self) -> None:
        """Fails if the migrated schema differs from the application models."""
        await asyncio.to_thread(command.check, self._config)

    async def revision(self) -> str | None:
        """The revision stored by Alembic, or ``None`` if no revision is stored."""
        async with self.engine.connect() as connection:
            if (await connection.execute(text("SELECT to_regclass('public.alembic_version')"))).scalar_one() is None:
                return None
            return (await connection.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()

    @staticmethod
    async def schema_of(connection: AsyncConnection) -> frozenset[tuple[str, ...]]:
        """All columns, constraints and indexes of the ``public`` schema, as a comparable set."""
        rows: set[tuple[str, ...]] = set()
        for query in _SCHEMA_QUERIES:
            rows.update(tuple(row) for row in (await connection.execute(text(query))).all())
        return frozenset(rows)

    async def schema(self) -> frozenset[tuple[str, ...]]:
        async with self.engine.connect() as connection:
            return await self.schema_of(connection)

    async def run_script(self, script: str) -> None:
        """Runs a SQL script with several statements in one transaction."""
        async with self.engine.connect() as connection:
            driver_connection = (await connection.get_raw_connection()).driver_connection
            assert driver_connection is not None
            async with driver_connection.transaction():
                await driver_connection.execute(script)

    async def upgrade_to_release(self, release: str) -> str:
        """Migrates to the revision of ``release``. Returns the revision."""
        revision, _ = RELEASE_DATASETS[release]
        await self.upgrade(revision)
        return revision

    async def load_release_data(self, release: str) -> None:
        """Stores the dataset of ``release``. Its INSERT statements name only the columns of that release."""
        _, dataset = RELEASE_DATASETS[release]
        await self.run_script((DATASET_DIRECTORY / dataset).read_text(encoding="utf-8"))

    async def seed_release(self, release: str) -> str:
        """Migrates to the revision of ``release`` and loads its dataset. Returns the revision."""
        revision = await self.upgrade_to_release(release)
        await self.load_release_data(release)
        return revision

    async def fetch(self, query: str, **parameters: Any) -> list[dict[str, Any]]:
        async with self.engine.connect() as connection:
            result = await connection.execute(text(query), parameters)
            return [dict(row) for row in result.mappings().all()]

    async def fetch_value(self, query: str, **parameters: Any) -> Any:
        async with self.engine.connect() as connection:
            return (await connection.execute(text(query), parameters)).scalar_one()

    @staticmethod
    async def data_fingerprint_of(driver_connection: Any) -> dict[str, tuple[int, str]]:
        """Row count and content digest of every table. The order of rows and columns does not matter.

        The asyncpg connection must be inside a transaction, because the settings
        are only set for that transaction.
        """
        for setting in _DIGEST_SETTINGS:
            await driver_connection.execute(setting)
        tables = await driver_connection.fetch(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
        )
        fingerprint = {}
        for (table,) in tables:
            summary = await driver_connection.fetchrow(_TABLE_DIGEST.format(table=table))
            fingerprint[table] = (summary["rows"], summary["digest"])
        return fingerprint

    async def data_fingerprint(self) -> dict[str, tuple[int, str]]:
        async with self.engine.connect() as connection:
            driver_connection = (await connection.get_raw_connection()).driver_connection
            assert driver_connection is not None
            async with driver_connection.transaction(readonly=True):
                return await self.data_fingerprint_of(driver_connection)

    async def assert_application_reads_all_data(self) -> None:
        """Reads the stored data in the same way as the application.

        Every row of every model table must be loaded. The repositories behind the
        session, job and documentation endpoints must return every row of every
        session.
        """
        session_factory = async_sessionmaker(self.engine, expire_on_commit=False)
        async with session_factory() as db:
            for table in Base.metadata.sorted_tables:
                loaded = 0
                result = await db.stream(select(*table.columns).execution_options(yield_per=_STREAM_BATCH_SIZE))
                async for partition in result.partitions():
                    loaded += len(partition)
                stored = (await db.execute(select(func.count()).select_from(table))).scalar_one()
                assert loaded == stored, f"{table.name}: loaded {loaded} of {stored} rows"

            session_ids = (await db.execute(select(Session.session_id))).scalars().all()
            expected = {
                "session data": await _count(db, SessionData),
                "jobs": await _count(db, Job),
                "documentation chunks": await _count(db, DocumentationChunk),
                "relevant chunks": await _count(db, RelevantChunk),
            }

        returned = dict.fromkeys(expected, 0)
        for session_id in session_ids:
            async with session_factory() as db:
                session = await SessionRepository(db).get_session(session_id)
                assert session is not None
                returned["session data"] += len(session["data"])

                jobs = JobRepository(db)
                listed_jobs = await jobs.get_jobs_by_session(session_id)
                returned["jobs"] += len(listed_jobs)
                for listed in listed_jobs:
                    status = await jobs.get_job_status(UUID(listed["jobId"]))
                    assert status["status"] == listed["status"]

                documentation = DocumentationRepository(db)
                chunks = await documentation.get_documentation_items_by_session(session_id)
                exported = await documentation.get_documentation_items_for_export(session_id)
                assert len(exported) == len(chunks)
                returned["documentation chunks"] += len(chunks)

                relevant = await RelevantChunkRepository(db).get_relevant_chunks(session_id=session_id)
                returned["relevant chunks"] += len(relevant)

        assert returned == expected


async def _count(db: Any, model: type[Base]) -> int:
    return (await db.execute(select(func.count()).select_from(model))).scalar_one()


@pytest.fixture(params=sorted(RELEASE_DATASETS))
def release(request: pytest.FixtureRequest) -> str:
    """Each published release. The data of each of them must survive an upgrade."""
    return str(request.param)


@pytest.fixture
def latest_release() -> str:
    """The newest release in ``RELEASE_DATASETS``. Later releases without new revisions have the same schema."""
    return max(RELEASE_DATASETS, key=lambda release: tuple(int(part) for part in release.split(".")))


@pytest_asyncio.fixture
async def migration_database() -> AsyncIterator[MigrationDatabase]:
    server_url = os.getenv("TEST_DATABASE_URL")
    if not server_url:
        pytest.skip("TEST_DATABASE_URL is required for migration tests")

    name = f"migration_test_{uuid4().hex[:16]}"
    url = make_url(server_url).set(database=name)
    admin_engine = create_async_engine(server_url, isolation_level="AUTOCOMMIT", poolclass=NullPool)
    try:
        async with admin_engine.connect() as connection:
            await connection.execute(text(f'CREATE DATABASE "{name}"'))
    except DBAPIError as error:
        await admin_engine.dispose()
        if getattr(error.orig, "sqlstate", None) == _INSUFFICIENT_PRIVILEGE:
            pytest.skip("The migration tests create scratch databases. The TEST_DATABASE_URL role needs CREATEDB.")
        raise

    engine = create_async_engine(url, poolclass=NullPool)
    try:
        # env.py also loads the local .env file into the environment. patch.dict
        # removes it and the target URL again after the test.
        with patch.dict(os.environ, {"DATABASE__URL": url.render_as_string(hide_password=False)}):
            yield MigrationDatabase(url, engine)
    finally:
        await engine.dispose()
        async with admin_engine.connect() as connection:
            await connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        await admin_engine.dispose()
