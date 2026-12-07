# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Checks of the Alembic revision scripts. No database is needed.

These checks are run in the build. They make sure that:

* the revisions form one ordered chain,
* every revision can be downgraded,
* no revision runs SQL outside the upgrade transaction,
* the whole history can be rendered as SQL,
* no revision is changed after a release.
"""

import ast
import hashlib
import io
import os
import re
import tokenize
from pathlib import Path
from unittest.mock import patch

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command

ALEMBIC_DIRECTORY = Path(__file__).resolve().parents[3] / "alembic"

# Revisions published in a release, with a fingerprint of their code. A deployed
# database stores only the revision id. A change to a shipped revision would reach
# new databases but not the existing ones, and the databases would differ. A fix
# therefore always goes into a new revision. New revisions of a release are added
# here with an empty fingerprint. The test then prints the value to fill in.
SHIPPED_REVISION_FINGERPRINTS = {
    # 1.0.0
    "001": "ae4309c50feb598ce83242d1118b34f9f93491bacb3f30e6bf652e29d363974b",
    "002": "7b2ae72e16370406547b75b58e049e305405f823ebac5a04cc7b17e1fdf598e8",
    "003": "230fb998416cdc1c57d90c076d994afca9b3606a286d998e462cebfb824b642f",
    "004": "2f04d38640a8baf88363da1a711c8bae97441474ba4d7d1d78a2f65108ccd6b2",
    "005": "8b7f6db249cc1a6b211e722944cf0c2be44963b92cf625e689d1758b7568a65f",
    "006": "d059c447f81e6fbcd9b7adbe70314221825885029835703177df74d12706fc0e",
    "007": "59affbb60f5287e7a2a758cb1c8847ed2d86434a8b6de509455eeb5ebde4c3b8",
    "008": "c6dda26c7a1d686adecb9ac54cfa35ef00346252a70b2e281730a00555823cdd",
    "009": "a35c327e7ab6b509b2c9b5f44ab9ac74f822d1fa2d45ffcfe48dc3fe40c9dca9",
}

# Comments are ignored, so the yearly update of the copyright header is not a
# change. Indentation and line ends are kept, so the code structure still counts.
_UNFINGERPRINTED_TOKENS = {tokenize.COMMENT, tokenize.NL, tokenize.ENCODING, tokenize.ENDMARKER}
_LAYOUT_TOKENS = {tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE}

_CONCURRENTLY = re.compile(r"\bconcurrently\b", re.IGNORECASE)


def _alembic_config(output_buffer: io.StringIO | None = None) -> Config:
    config = Config(output_buffer=output_buffer)
    config.set_main_option("script_location", str(ALEMBIC_DIRECTORY))
    config.set_main_option("path_separator", "os")
    return config


def _revisions_in_order() -> list[str]:
    script_directory = ScriptDirectory.from_config(_alembic_config())
    return [script.revision for script in reversed(list(script_directory.walk_revisions()))]


def _parse_revision(revision: str) -> ast.Module:
    script = ScriptDirectory.from_config(_alembic_config()).get_revision(revision)
    assert script is not None
    return ast.parse(Path(script.path).read_text(encoding="utf-8"))


def _code_fingerprint(path: Path) -> str:
    with path.open("rb") as source:
        tokens = [
            tokenize.tok_name[token.type] if token.type in _LAYOUT_TOKENS else token.string
            for token in tokenize.tokenize(source.readline)
            if token.type not in _UNFINGERPRINTED_TOKENS
        ]
    return hashlib.sha256("\x00".join(tokens).encode()).hexdigest()


def test_revisions_form_one_numbered_chain() -> None:
    script_directory = ScriptDirectory.from_config(_alembic_config())
    revisions = _revisions_in_order()

    assert script_directory.get_heads() == [revisions[-1]], "the history must have exactly one head"
    assert script_directory.get_bases() == ["001"], "the history must have exactly one base"
    assert revisions == [f"{number:03d}" for number in range(1, len(revisions) + 1)]

    for previous, current in zip(revisions, revisions[1:]):
        script = script_directory.get_revision(current)
        assert script is not None
        assert script.down_revision == previous, f"revision {current} must follow {previous}"
        assert Path(script.path).name.startswith(f"{current}_"), (
            f"the file name of revision {current} must start with {current}_"
        )


def test_shipped_revisions_are_unchanged() -> None:
    script_directory = ScriptDirectory.from_config(_alembic_config())
    changed = []
    unrecorded = {}
    for revision, expected in SHIPPED_REVISION_FINGERPRINTS.items():
        script = script_directory.get_revision(revision)
        assert script is not None, f"shipped revision {revision} is missing"
        actual = _code_fingerprint(Path(script.path))
        if not expected:
            unrecorded[revision] = actual
        elif actual != expected:
            changed.append(revision)

    # New revisions of a release are first added with an empty fingerprint. The
    # value to fill in is printed here. A value that is already set is never printed.
    assert not unrecorded, f"Record the fingerprints of the newly shipped revisions: {unrecorded}"
    assert not changed, (
        f"Revisions {changed} were shipped in a release and must not be changed. "
        "Deployed databases already ran them. The change belongs in a new revision."
    )


def test_unreleased_revisions_follow_the_shipped_ones() -> None:
    revisions = _revisions_in_order()
    shipped = list(SHIPPED_REVISION_FINGERPRINTS)

    assert revisions[: len(shipped)] == shipped


@pytest.mark.parametrize("revision", _revisions_in_order())
def test_revision_implements_downgrade(revision: str) -> None:
    module = _parse_revision(revision)
    downgrade = next(
        (node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "downgrade"), None
    )

    assert downgrade is not None, f"revision {revision} has no downgrade()"
    statements = [
        statement
        for statement in downgrade.body
        if not isinstance(statement, ast.Pass)
        and not (isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Constant))
    ]
    assert statements, f"downgrade() of revision {revision} does nothing"


@pytest.mark.parametrize("revision", _revisions_in_order())
def test_revision_stays_inside_the_upgrade_transaction(revision: str) -> None:
    """An upgrade is atomic only if every revision stays inside its transaction.

    ``autocommit_block()`` commits everything that ran before it. ``CREATE INDEX
    CONCURRENTLY`` (``postgresql_concurrently=True``) is not allowed in a transaction.
    """
    module = _parse_revision(revision)
    docstrings = {
        id(node.value)
        for node in ast.walk(module)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    escapes = [
        node.lineno
        for node in ast.walk(module)
        if (isinstance(node, ast.Attribute) and node.attr == "autocommit_block")
        or (isinstance(node, ast.keyword) and node.arg == "postgresql_concurrently")
        or (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and _CONCURRENTLY.search(node.value)
        )
    ]

    assert not escapes, f"revision {revision} runs SQL outside the upgrade transaction (lines {escapes})"


def test_whole_history_renders_as_offline_sql() -> None:
    """An upgrade is reviewed before it runs with ``alembic upgrade head --sql``."""
    output = io.StringIO()

    # env.py also loads the local .env file into the environment. patch.dict removes it again.
    with patch.dict(os.environ, {"DATABASE__URL": "postgresql+asyncpg://offline@localhost/offline"}):
        command.upgrade(_alembic_config(output), "head", sql=True)

    script = output.getvalue()
    assert "CREATE TABLE sessions" in script
    assert f"UPDATE alembic_version SET version_num='{_revisions_in_order()[-1]}'" in script
    assert script.lstrip().startswith("BEGIN;") and script.rstrip().endswith("COMMIT;")
    assert script.count("BEGIN;") == script.count("COMMIT;") == 1, "the whole upgrade must run in one transaction"
