# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Regression tests for the ``Documentation`` API model behaviour that the
``PUT /session/{id}/documentation/{doc_id}`` import endpoint relies on to
distinguish a schema mismatch from an explicitly empty import before replacing
stored chunks."""

from src.session.schema import Documentation


def test_unknown_keys_of_a_stored_document_are_left_out() -> None:
    """A document read from storage must fit the response schema, which has no
    room for unknown keys, so they are dropped instead of being returned."""
    conndev_payload = {
        "namespace": "urn:ietf:params:scim:schemas:core:2.0:Group",
        "attributes": [{"name": "displayName", "type": "string"}],
        "locator": "/Groups",
        "name": "Group",
        "uid": "Group",
    }

    document = Documentation.model_validate(conndev_payload)

    assert document.chunks == []
    assert "chunks" not in document.model_fields_set
    assert document.model_dump(by_alias=True) == {"docId": None, "chunks": []}


def test_explicit_empty_chunks_is_distinguishable_from_mismatch() -> None:
    """An intentional empty import sets ``chunks`` explicitly, which lets the
    endpoint report a different message than a schema mismatch."""
    document = Documentation.model_validate({"chunks": []})

    assert document.chunks == []
    assert "chunks" in document.model_fields_set


def test_valid_chunk_bundle_parses_chunks() -> None:
    document = Documentation.model_validate(
        {
            "docId": "11111111-1111-1111-1111-111111111111",
            "chunks": [
                {
                    "chunkId": "22222222-2222-2222-2222-222222222222",
                    "source": "upload",
                    "content": "hello",
                    "createdAt": "2026-07-09T00:00:00Z",
                }
            ],
        }
    )

    assert len(document.chunks) == 1
    assert document.chunks[0].content == "hello"
