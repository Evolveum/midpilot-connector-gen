import asyncio
import logging
import re
from uuid import UUID

from src.core.db import async_session_maker
from src.database.repositories.documentation_repository import DocumentationRepository

logger = logging.getLogger(__name__)


async def extract_sequence(
    chunk_id: str, start_pattern: str, end_pattern: str, enable_marker_blending: bool = False
) -> str:
    """
    Extract sequence from text using start and end sequences.

    Args:
        chunk_id: str - chunk ID to fetch the text from the database
        start_pattern: str - the exact opening phrase from the documentation (word-for-word, searchable)
        end_pattern: str - the exact closing phrase from the documentation (word-for-word, searchable)
        enable_marker_blending: bool - whether to enable marker blending
    """
    text = ""
    async with async_session_maker() as db:
        doc_repo = DocumentationRepository(db)
        doc = await doc_repo.get_documentation_item(UUID(chunk_id))
        text = doc["content"] if doc and "content" in doc else ""

    if not text:
        logger.warning("[Digester:Sequences] No text found for chunk ID: %s", chunk_id)
        return ""

    start_match = await asyncio.to_thread(lambda: re.search(re.escape(start_pattern), text))
    start_index = start_match.start() if start_match else 0
    offset = start_index + len(start_pattern) if not enable_marker_blending else start_index
    end_match = (
        await asyncio.to_thread(lambda: re.search(re.escape(end_pattern), text[offset:])) if start_match else None
    )

    if not start_match or not end_match:
        logger.warning(
            "[Digester:Sequences] Failed to find valid sequence in chunk %s (start found: %s, end found: %s)",
            chunk_id,
            start_match is not None,
            end_match is not None,
        )
        return ""

    end_index = offset + end_match.end()
    full_sequence = text[start_match.start() : end_index]
    logger.debug(
        "[Digester:Sequences] Extracted sequence: %s, Start index: %d, End index: %d",
        full_sequence,
        start_match.start(),
        end_index,
    )
    return full_sequence
