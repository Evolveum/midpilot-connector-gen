# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""What a deployment needs from ``alembic upgrade head`` (PostgreSQL).

These tests check that:

* the revisions run in order and can be downgraded,
* the result matches the application models,
* a repeated upgrade changes nothing,
* a failed upgrade leaves the database unchanged,
* the data of every published release survives an upgrade and a rollback,
* the code of the latest release still works with the upgraded schema.
"""

import shutil
from pathlib import Path

import pytest
from sqlalchemy.exc import DBAPIError

# The first probe changes the schema and the data. A rollback that misses it is detected.
_APPLIED_PROBE = """
import sqlalchemy as sa
from alembic import op

revision = "900"
down_revision = "{down_revision}"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("atomicity_probe", sa.Text(), nullable=True))
    op.execute("UPDATE sessions SET atomicity_probe = 'applied', updated_at = NOW()")
    op.execute("DELETE FROM session_data")


def downgrade() -> None:
    op.drop_column("sessions", "atomicity_probe")
"""

_FAILING_PROBE = """
from alembic import op

revision = "901"
down_revision = "900"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("SELECT 1 / 0")


def downgrade() -> None:
    pass
"""

# What the code of a release needs from each column: the same type, and a way to store
# a row without a value for the column.
_COLUMNS = """
    SELECT table_name, column_name, udt_name, character_maximum_length,
           is_nullable = 'YES' AS nullable,
           column_default IS NOT NULL OR is_identity = 'YES' OR is_generated = 'ALWAYS' AS has_default
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name <> 'alembic_version'
"""

Columns = dict[tuple[str, str], dict]


async def _columns(database) -> Columns:
    return {(row["table_name"], row["column_name"]): row for row in await database.fetch(_COLUMNS)}


def _incompatible_columns(release: Columns, head: Columns) -> list[str]:
    """The column changes that break the code of the release."""
    release_tables = {table for table, _ in release}
    problems = []
    for key, old in release.items():
        new = head.get(key)
        name = ".".join(key)
        if new is None:
            problems.append(f"{name} is removed or renamed")
        elif (new["udt_name"], new["character_maximum_length"]) != (old["udt_name"], old["character_maximum_length"]):
            problems.append(f"{name} has another type")
        elif old["nullable"] and not (new["nullable"] or new["has_default"]):
            problems.append(f"{name} no longer allows NULL and has no default")
    for key, new in head.items():
        if key[0] in release_tables and key not in release and not (new["nullable"] or new["has_default"]):
            problems.append(f"{'.'.join(key)} is new, does not allow NULL and has no default")
    return problems


@pytest.mark.asyncio
async def test_every_revision_upgrades_and_downgrades_in_order(migration_database) -> None:
    history = migration_database.history()

    for revision in history:
        await migration_database.upgrade(revision)
        assert await migration_database.revision() == revision
    await migration_database.check()
    head_schema = await migration_database.schema()

    for previous in reversed([None, *history[:-1]]):
        await migration_database.downgrade(previous or "base")
        assert await migration_database.revision() == previous

    tables = await migration_database.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    assert [row["tablename"] for row in tables] == ["alembic_version"], "downgrade to base must remove every table"

    await migration_database.upgrade("head")
    assert await migration_database.schema() == head_schema


@pytest.mark.asyncio
async def test_release_data_survives_upgrade_and_rollback(migration_database, release) -> None:
    release_revision = await migration_database.seed_release(release)
    release_data = await migration_database.data_fingerprint()

    await migration_database.upgrade("head")
    assert await migration_database.revision() == migration_database.history()[-1]
    await migration_database.check()
    await migration_database.assert_application_reads_all_data()
    upgraded_data = await migration_database.data_fingerprint()

    await migration_database.downgrade(release_revision)
    assert await migration_database.data_fingerprint() == release_data, "rollback to the release must restore its data"

    await migration_database.upgrade("head")
    assert await migration_database.data_fingerprint() == upgraded_data


@pytest.mark.asyncio
async def test_repeated_upgrade_changes_nothing(migration_database, release) -> None:
    await migration_database.seed_release(release)
    await migration_database.upgrade("head")
    revision = await migration_database.revision()
    schema = await migration_database.schema()
    data = await migration_database.data_fingerprint()

    await migration_database.upgrade("head")

    assert await migration_database.revision() == revision
    assert await migration_database.schema() == schema
    assert await migration_database.data_fingerprint() == data


@pytest.mark.asyncio
async def test_failed_upgrade_leaves_the_database_unchanged(migration_database, release, tmp_path: Path) -> None:
    """All missing revisions run in one transaction. One failure undoes the revisions before it."""
    release_revision = await migration_database.seed_release(release)
    schema = await migration_database.schema()
    data = await migration_database.data_fingerprint()

    scripts = tmp_path / "alembic"
    shutil.copytree(migration_database.script_location, scripts, ignore=shutil.ignore_patterns("__pycache__"))
    head = migration_database.history()[-1]
    (scripts / "versions" / "900_atomicity_probe_applied.py").write_text(_APPLIED_PROBE.format(down_revision=head))
    (scripts / "versions" / "901_atomicity_probe_failing.py").write_text(_FAILING_PROBE)

    with pytest.raises(DBAPIError, match="division by zero"):
        await migration_database.using_scripts(scripts).upgrade("head")

    assert await migration_database.revision() == release_revision
    assert await migration_database.schema() == schema
    assert await migration_database.data_fingerprint() == data


@pytest.mark.asyncio
async def test_latest_release_can_use_the_new_schema(migration_database, latest_release) -> None:
    """The code of the latest release still works after the upgrade to the newest revision.

    That code knows only the columns of its own schema. A revision therefore must not
    remove, rename or retype such a column. A column that the release can leave empty
    must still allow NULL or have a default. A new column in an existing table must
    allow NULL or have a default too, because the release does not write it. A change
    that breaks these rules is split over two releases.
    """
    await migration_database.upgrade_to_release(latest_release)
    release_columns = await _columns(migration_database)
    await migration_database.upgrade("head")

    problems = _incompatible_columns(release_columns, await _columns(migration_database))
    assert not problems, f"release {latest_release} cannot use the new schema: {problems}"

    # The dataset is stored with the INSERT statements of the release. New constraints must accept them.
    await migration_database.load_release_data(latest_release)
