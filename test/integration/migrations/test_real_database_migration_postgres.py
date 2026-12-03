# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Upgrade and rollback of a copy of a real database (PostgreSQL).

The test is run only if ``MIGRATION_TEST_SOURCE_DATABASE_URL`` is set. It can name a
local database or staging. It must never name production: every row is copied to the
machine that runs the test, and production holds sensitive user data.

The source is only read, in one read-only snapshot. A scratch copy is migrated and
these conditions are checked:

* The source has a revision that is known to this code.
* The source schema is exactly what the migrations create for that revision.
* The copy has the same rows and values as the source.
* After the upgrade, the schema matches the application models.
* After the upgrade, every row can be read by the application.
* After a downgrade to the source revision, the data is the same as in the source.
"""

import os
import tempfile
from graphlib import TopologicalSorter
from typing import Any, Awaitable, Callable

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, create_async_engine
from sqlalchemy.pool import NullPool

SOURCE_URL_VARIABLE = "MIGRATION_TEST_SOURCE_DATABASE_URL"

Fingerprint = dict[str, tuple[int, str]]

_FOREIGN_KEYS = """
    SELECT c.conrelid::regclass::text AS child, c.confrelid::regclass::text AS parent
    FROM pg_constraint AS c
    JOIN pg_namespace AS n ON n.oid = c.connamespace
    WHERE c.contype = 'f' AND n.nspname = 'public'
"""

_COLUMNS = """
    SELECT table_name, column_name
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name <> 'alembic_version'
    ORDER BY table_name, ordinal_position
"""


async def _tables_parents_first(connection: AsyncConnection) -> list[tuple[str, list[str]]]:
    columns: dict[str, list[str]] = {}
    for table, column in (await connection.execute(text(_COLUMNS))).all():
        columns.setdefault(table, []).append(column)
    dependencies: dict[str, set[str]] = {table: set() for table in columns}
    for child, parent in (await connection.execute(text(_FOREIGN_KEYS))).all():
        if child != parent:
            dependencies[child].add(parent)
    return [(table, columns[table]) for table in TopologicalSorter(dependencies).static_order()]


async def _copy_snapshot(
    source: AsyncConnection,
    target: AsyncConnection,
    tables: list[tuple[str, list[str]]],
    fingerprint_of: Callable[[Any], Awaitable[Fingerprint]],
) -> Fingerprint:
    """Copies every table from one read-only snapshot of the source. Returns its fingerprint.

    ``target`` must already be in a transaction. The rows are written through its
    driver connection, so they are committed with that transaction.
    """
    source_driver = (await source.get_raw_connection()).driver_connection
    target_driver = (await target.get_raw_connection()).driver_connection
    assert source_driver is not None and target_driver is not None
    async with source_driver.transaction(isolation="repeatable_read", readonly=True):
        for table, columns in tables:
            with tempfile.TemporaryFile() as buffer:
                await source_driver.copy_from_table(table, columns=columns, output=buffer, format="binary")
                buffer.seek(0)
                await target_driver.copy_to_table(table, columns=columns, source=buffer, format="binary")
        return await fingerprint_of(source_driver)


@pytest.mark.asyncio
async def test_real_database_upgrades_and_rolls_back_without_data_loss(migration_database) -> None:
    source_url = os.getenv(SOURCE_URL_VARIABLE)
    if not source_url:
        pytest.skip(f"{SOURCE_URL_VARIABLE} is not set, so no real database is tested.")

    source_engine = create_async_engine(source_url, poolclass=NullPool)
    try:
        async with source_engine.connect() as source:
            source_revision = (await source.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
            assert source_revision in migration_database.history(), f"source is at unknown revision {source_revision}"
            source_schema = await migration_database.schema_of(source)
            await source.rollback()

            await migration_database.upgrade(source_revision)
            assert await migration_database.schema() == source_schema, "the source schema differs from its revision"

            async with migration_database.engine.begin() as target:
                tables = await _tables_parents_first(target)
                source_data = await _copy_snapshot(source, target, tables, migration_database.data_fingerprint_of)
    finally:
        await source_engine.dispose()
    assert await migration_database.data_fingerprint() == source_data, "the copy differs from the source"

    await migration_database.upgrade("head")
    assert await migration_database.revision() == migration_database.history()[-1]
    await migration_database.check()
    await migration_database.assert_application_reads_all_data()

    await migration_database.downgrade(source_revision)
    assert await migration_database.data_fingerprint() == source_data, "rollback must restore the source data"
