# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""What a deployment needs from ``alembic upgrade head`` (PostgreSQL).

These tests check that:

* the revisions run in order and can be downgraded,
* the result matches the application models,
* a repeated upgrade changes nothing,
* a failed upgrade leaves the database unchanged,
* the data of every published release survives an upgrade and a rollback.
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
