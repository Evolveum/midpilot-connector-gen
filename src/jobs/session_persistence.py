# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

"""Persistence of scheduled-job pointers and finished results into a session.

Scheduled jobs and their session pointers are written in the caller-owned transaction. Finished
jobs store their relevance-stripped result under the configured session key and replace the
relevant-chunk rows for that key.
"""

import logging
from typing import Any, Dict
from uuid import UUID

from src.core.db import async_session_maker
from src.core.job_execution import get_current_execution
from src.database.repositories.job_repository import JobRepository
from src.database.repositories.relevant_chunk_repository import RelevantChunkRepository
from src.database.repositories.session_repository import SessionRepository
from src.documents.relevance import (
    extract_relevant_rows_for_storage as _extract_relevant_rows_for_storage,
)
from src.documents.relevance import (
    strip_relevance_from_session_payload as _strip_relevance_from_session_payload,
)
from src.documents.relevance import (
    unwrap_result_payload as _unwrap_result_payload,
)
from src.jobs import lifecycle
from src.jobs.errors import JobClaimLostError
from src.shared.session_keys import JobSessionKeys

logger = logging.getLogger(__name__)


async def persist_job_pointer(
    repo: SessionRepository,
    session_id: UUID,
    keys: JobSessionKeys,
    session_input: Dict[str, Any],
    job_id: UUID,
) -> None:
    """
    Persist a scheduled job's pointer: ``keys.job_id`` (stringified job id) and ``keys.input``.

    ``session_input`` holds identifiers and caller-supplied metadata only; the complete
    job input stays in ``jobs.input``. The job row and pointer remain in the caller's
    transaction so HTTP request dependencies can commit them together after response
    validation and non-HTTP callers can choose their own transaction boundary.
    """
    await repo.update_session(
        session_id,
        {
            keys.job_id: str(job_id),
            keys.input: session_input,
        },
    )


async def persist_result_to_session(
    *,
    job_id: UUID,
    session_id: UUID,
    session_result_key: str,
    result_dict: Any,
) -> bool:
    """Store the job result under ``session_result_key`` and refresh relevant-chunk rows.

    Failures are recorded on the job and re-raised so the execution cannot be
    reported as finished without its promised session result.
    """
    try:
        async with async_session_maker() as db:
            repo = SessionRepository(db)
            relevant_repo = RelevantChunkRepository(db)
            execution = get_current_execution()
            if execution is not None:
                await JobRepository(db).acquire_execution_fence(
                    job_id,
                    worker_id=execution.worker_id,
                    execution_token=execution.execution_token,
                )

            if isinstance(result_dict, dict):
                session_payload: Any
                if isinstance(result_dict.get("result"), dict):
                    session_payload = _unwrap_result_payload(result_dict)
                else:
                    session_payload = result_dict

                session_payload = _strip_relevance_from_session_payload(
                    session_payload,
                    result_key=session_result_key,
                )
                persisted = await repo.update_result_if_current_job(
                    session_id=session_id,
                    result_key=session_result_key,
                    job_id=job_id,
                    value=session_payload,
                )
                if not persisted:
                    await db.rollback()
                    return False

                relevant_rows = _extract_relevant_rows_for_storage(
                    result_dict,
                    result_key=session_result_key,
                )
                await relevant_repo.replace_relevant_chunks_for_result(
                    session_id=session_id,
                    result_key=session_result_key,
                    chunks=relevant_rows,
                )
            else:
                persisted = await repo.update_result_if_current_job(
                    session_id=session_id,
                    result_key=session_result_key,
                    job_id=job_id,
                    value=result_dict,
                )
                if not persisted:
                    await db.rollback()
                    return False

            await db.commit()
            return True
    except JobClaimLostError:
        raise
    except Exception:
        # The job error is shown to the user; the cause stays in the logged traceback.
        error_msg = "Session persistence failed"
        logger.exception("[Jobs:SessionPersistence] Session persistence failed for result key %s", session_result_key)
        try:
            await lifecycle._append_job_error_now(job_id, error_msg)
        except JobClaimLostError:
            raise
        except Exception:
            logger.exception("[Jobs:SessionPersistence] Failed to record the session persistence error")
        raise
