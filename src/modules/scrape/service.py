# Copyright (C) 2010-2026 Evolveum and contributors
#
# Licensed under the EUPL-1.2 or later.

import asyncio
import logging
from typing import Any, Dict, List, Optional
from uuid import UUID

from crawl4ai.utils import get_base_domain  # type: ignore

from src.config import config
from src.core.concurrency import TaskScope
from src.core.db import async_session_maker
from src.core.llm import raise_if_llm_unavailable
from src.database.repositories.documentation_repository import DocumentationRepository, DocumentationWriteBatch
from src.database.repositories.job_repository import JobRepository
from src.documents import SavedDocumentation
from src.documents.processing.processor import process_all_documentations
from src.documents.processing.schema import ChunkProcessingError
from src.jobs import append_job_error, update_job_progress
from src.modules.scrape.core.scraper import scraper_loop
from src.modules.scrape.schema import ScrapeJobInput, ScrapeResult
from src.session.schema import DocumentationItem
from src.session.service import build_group_documentation_response
from src.shared.clock import utc_now
from src.shared.enums import JobStage
from src.shared.job_types import JobType
from src.shared.normalize import normalize_url

logger = logging.getLogger(__name__)


async def _run_scrape_async(
    scrape_request: ScrapeJobInput, job_id: UUID, session_id: Optional[UUID] = None
) -> ScrapeResult:
    if not scrape_request.skip_cache and session_id:
        logger.info(
            "[Scrape] Job %s (session %s): skipCache is false, checking for existing documentation items in tenant sessions for the same input",
            str(job_id),
            str(session_id),
        )
        async with async_session_maker() as db:
            job_repo = JobRepository(db)
            created_at_limits = utc_now() - config.scrape_and_process.scrape_input_check_interval
            normalized_input = scrape_request.model_dump(by_alias=True, exclude={"skip_cache"})
            latest_job = await job_repo.get_job_by_input(
                JobType.SCRAPE_RELEVANT_DOCUMENTATION,
                normalized_input,
                created_at_limits,
                requesting_session_id=session_id,
            )
            if latest_job:
                logger.info(
                    "[Scrape] Job %s: Found previous job %s with same input created at %s, reusing its documentation items",
                    job_id,
                    str(latest_job.job_id),
                    latest_job.created_at.isoformat(),
                )
                doc_repo = DocumentationRepository(db)
                doc_items = await doc_repo.get_documentation_items_by_session_and_job(
                    latest_job.session_id, latest_job.job_id
                )
                if doc_items:
                    logger.info(
                        "[Scrape] Job %s: Found %s documentation items from previous job %s, saving to current session",
                        job_id,
                        len(doc_items),
                        latest_job.job_id,
                    )
                    # Save these items to the current session
                    existing_docs_loaded = await doc_repo.get_documentation_items_by_session(session_id)
                    existing_docs_urls = {
                        normalize_url(item.get("url")) for item in existing_docs_loaded if item.get("url")
                    }
                    new_docs = [item for item in doc_items if normalize_url(item.get("url")) not in existing_docs_urls]
                    inserted_chunks_count = 0
                    write_batch = DocumentationWriteBatch(db, config.jobs.documentation_write_batch_size)
                    for chunk in new_docs:
                        chunk_id = await doc_repo.create_documentation_item(
                            session_id=session_id,
                            source="scraper",
                            original_job_id=job_id,
                            content=chunk["content"],
                            doc_id=chunk["docId"],
                            url=chunk["url"],
                            summary=chunk["summary"],
                            metadata=chunk["metadata"],
                        )
                        if chunk_id:
                            inserted_chunks_count += 1
                        await write_batch.record_write()
                    for chunk in existing_docs_loaded:
                        raw_chunk_id = chunk.get("chunkId")
                        if not raw_chunk_id:
                            logger.warning(
                                "[Scrape] Job %s: Existing documentation item in session is missing ID, cannot link to job %s",
                                job_id,
                                job_id,
                            )
                            continue
                        chunk_id = UUID(str(raw_chunk_id))
                        if chunk_id:
                            update_res = await doc_repo.update_documentation_item(
                                chunk_id=chunk_id, original_job_id=job_id
                            )
                            if not update_res:
                                logger.warning(
                                    "[Scrape] Job %s: Failed to update existing documentation item with ID %s to link to job %s",
                                    job_id,
                                    chunk_id,
                                    job_id,
                                )
                            else:
                                await write_batch.record_write()
                        else:
                            logger.warning(
                                "[Scrape] Job %s: Existing documentation item in session is missing ID, cannot link to job %s",
                                job_id,
                                job_id,
                            )

                    await write_batch.commit_pending()
                    logger.info(
                        "[Scrape] Job %s: Saved %s chunks to session",
                        job_id,
                        inserted_chunks_count,
                    )

                    orig_job_result = latest_job.result or {}
                    saved_documentation_urls = {normalize_url(item.get("url")) for item in doc_items if item.get("url")}

                    reused_doc_rows_for_export = await doc_repo.get_documentation_items_for_export(session_id)
                    if saved_documentation_urls:
                        reused_doc_rows_for_export = [
                            item
                            for item in reused_doc_rows_for_export
                            if normalize_url(item.get("url")) in saved_documentation_urls
                        ]
                    else:
                        reused_doc_rows_for_export = []

                    return ScrapeResult(
                        finish_reason="reused_previous_session_data",
                        saved_documentations_count=orig_job_result.get("savedDocumentationsCount", 0),
                        saved_chunks_count=inserted_chunks_count,
                        saved_documentations=build_group_documentation_response(reused_doc_rows_for_export),
                    )
                else:
                    logger.warning(
                        "[Scrape] Job %s: No documentation items found from previous job %s, proceeding with fresh scrape",
                        job_id,
                        latest_job.job_id,
                    )
            else:
                logger.info(
                    "[Scrape] Job %s: No previous job found with same input since %s, proceeding with fresh scrape",
                    job_id,
                    created_at_limits.isoformat(),
                )

    logger.info("[Scrape] Starting scrape job %s for session %s", job_id, session_id)
    await update_job_progress(job_id, stage=JobStage.running, message="initializing scraper")

    if not scrape_request.starter_links:
        logger.warning("[Scrape] No starter links provided for job %s", job_id)
        await update_job_progress(job_id, stage=JobStage.failed, message="no-starter-links provided")
        return ScrapeResult(
            finish_reason="no-starter-links",
            saved_documentations_count=0,
            saved_chunks_count=0,
            saved_documentations=[],
        )

    # Trusted domains
    trusted_domains = list({get_base_domain(u) for u in scrape_request.starter_links})
    logger.info("[Scrape] Trusted domains for job %s: %s", job_id, trusted_domains)

    forbidden_url_parts = config.scrape_and_process.forbidden_url_parts

    # Main scrape loop
    saved_documentations: Dict[str, SavedDocumentation] = {}
    irrelevant_links: List[str] = []
    links = list(scrape_request.starter_links)

    existing_documentation_chunks: List[Dict[str, Any]] = []
    existing_documentation_chunks_urls: set[str] = set()
    doc_rows_for_export: List[Dict[str, Any]] = []
    if session_id:
        async with async_session_maker() as db:
            doc_repo = DocumentationRepository(db)
            existing_documentation_chunks = await doc_repo.get_documentation_items_by_session(session_id)
        existing_documentation_chunks_urls = {
            normalize_url(url) for item in existing_documentation_chunks for url in [item.get("url")] if url
        }
        logger.info(
            "[Scrape] Job %s: Session currently has %s documentation entries (%s unique URLs)",
            job_id,
            len(existing_documentation_chunks),
            len(existing_documentation_chunks_urls),
        )

    async with TaskScope(f"scrape-chunk-processing:{job_id}") as processing_scope:
        processing_tasks: List[
            tuple[SavedDocumentation, asyncio.Task[tuple[List[DocumentationItem], List[ChunkProcessingError]]]]
        ] = []
        processing_semaphore = asyncio.Semaphore(config.scrape_and_process.max_concurrent)
        scheduled_documentations: List[SavedDocumentation] = []
        scheduled_documentation_urls: set[str] = set()

        async def on_documentation_scraped(documentation: SavedDocumentation) -> None:
            normalized_documentation_url = normalize_url(documentation.url)
            if normalized_documentation_url in existing_documentation_chunks_urls:
                return
            if normalized_documentation_url in scheduled_documentation_urls:
                return
            scheduled_documentation_urls.add(normalized_documentation_url)
            scheduled_documentations.append(documentation)
            processing_tasks.append(
                (
                    documentation,
                    processing_scope.start(
                        process_all_documentations(
                            [documentation],
                            app=scrape_request.application_name,
                            app_version=scrape_request.application_version,
                            source="scraper",
                            semaphore=processing_semaphore,
                            chunk_length=config.scrape_and_process.chunk_length,
                        )
                    ),
                )
            )

        max_iters = max(0, config.scrape_and_process.max_scraper_iterations)
        if max_iters <= 0:
            logger.error(
                "[Scrape] Invalid scraper iterations value %s for job %s",
                config.scrape_and_process.max_scraper_iterations,
                job_id,
            )
            await update_job_progress(job_id, stage=JobStage.failed, message="wrong-scraper-iterations-value")
            return ScrapeResult(
                finish_reason="wrong-scraper-iterations-value",
                saved_documentations_count=0,
                saved_chunks_count=0,
                saved_documentations=[],
            )

        logger.info("[Scrape] Starting scraper loop for job %s with max %s iterations", job_id, max_iters)

        finish_reason = "max-iterations-reached"

        for curr_iter in range(1, max_iters + 1):
            logger.info(
                "[Scrape] Job %s: Starting iteration %s/%s with %s links to scrape",
                job_id,
                curr_iter,
                max_iters,
                len(links),
            )
            await update_job_progress(
                job_id,
                processing_completed=curr_iter - 1,
                total_processing=max_iters,
                stage="scraping",
                message=f"running iteration {curr_iter}/{max_iters}",
            )

            logger.debug(
                "[Scrape:Filter] Job %s: Iteration %s/%s context: %s links to scrape, %s saved documentations, %s tracked irrelevant links",
                job_id,
                curr_iter,
                max_iters,
                len(links),
                len(saved_documentations),
                len(irrelevant_links),
            )

            saved_docs_before_iter = len(saved_documentations)
            new_links = await scraper_loop(
                links_to_scrape=links,
                app=scrape_request.application_name,
                app_version=scrape_request.application_version,
                curr_iteration=curr_iter,
                irrelevant_links=irrelevant_links,
                saved_documentations=saved_documentations,
                trusted_domains=trusted_domains,
                forbidden_url_parts=forbidden_url_parts,
                last_iteration=(curr_iter == max_iters),
                on_documentation_scraped=on_documentation_scraped,
            )
            saved_docs_after_iter = len(saved_documentations)
            iter_saved_docs = max(0, saved_docs_after_iter - saved_docs_before_iter)

            logger.info(
                "[Scrape] Job %s: Iteration %s/%s complete. New links: %s, in-memory scraped docs: %s (+%s this iteration)",
                job_id,
                curr_iter,
                max_iters,
                len(new_links),
                saved_docs_after_iter,
                iter_saved_docs,
            )

            # Update progress after iteration completes
            await update_job_progress(
                job_id,
                processing_completed=curr_iter,
                total_processing=max_iters,
                stage="scraping",
                message=f"completed iteration {curr_iter}/{max_iters}",
            )

            if not new_links:
                logger.info(
                    "[Scrape] Job %s: No more links to scrape, finishing early at iteration %s", job_id, curr_iter
                )
                finish_reason = "no-more-links"
                break
            links = new_links

        # Finalize chunk processing tasks that have been running in parallel with scraping.
        documentation_chunks: List[DocumentationItem] = []
        if processing_tasks:
            logger.info(
                "[Scrape] Job %s: Awaiting %s chunk-processing tasks for %s scheduled documentations",
                job_id,
                len(processing_tasks),
                len(scheduled_documentations),
            )
            await update_job_progress(job_id, stage=JobStage.processing_chunks, message="finalizing chunk processing")
            processed_batches = await asyncio.gather(*(task for _, task in processing_tasks), return_exceptions=True)
            for (documentation, _), batch in zip(processing_tasks, processed_batches):
                if isinstance(batch, BaseException):
                    raise_if_llm_unavailable(batch, context="processing scraped documentation")
                    logger.exception(
                        "[Scrape] Job %s: Documentation processing failed for %s",
                        job_id,
                        documentation.url,
                        exc_info=batch,
                    )
                    # The job error is shown to the user; the cause stays in the logged traceback.
                    await append_job_error(job_id, f"Documentation processing failed for {documentation.url}")
                    continue

                chunks, chunk_errors = batch
                documentation_chunks.extend(chunks)
                for chunk_error in chunk_errors:
                    logger.warning(
                        "[Scrape] Job %s: Chunk %s of %s failed: %s",
                        job_id,
                        chunk_error.chunk_index,
                        chunk_error.url,
                        chunk_error.error,
                    )
                    # The failure text is logged above and kept out of the job error shown to the user.
                    await append_job_error(
                        job_id,
                        f"Chunk {chunk_error.chunk_index} of {chunk_error.url} skipped after failure",
                    )
        else:
            logger.info(
                "[Scrape] Job %s: No new documentations queued for chunk processing (scraped URLs were already present or no docs were scraped)",
                job_id,
            )

    if session_id:
        async with async_session_maker() as db:
            doc_repo = DocumentationRepository(db)
            write_batch = DocumentationWriteBatch(db, config.jobs.documentation_write_batch_size)

            for chunk in existing_documentation_chunks:
                raw_chunk_id = chunk.get("chunkId")
                if not raw_chunk_id:
                    logger.warning(
                        "[Scrape] Job %s: Existing documentation item in session is missing ID, cannot link to job %s",
                        job_id,
                        job_id,
                    )
                    continue

                chunk_id = UUID(str(raw_chunk_id))
                update_res = await doc_repo.update_documentation_item(chunk_id=chunk_id, original_job_id=job_id)
                if update_res:
                    await write_batch.record_write()
                else:
                    logger.warning(
                        "[Scrape] Job %s: Failed to update existing documentation item with ID %s to link to job %s",
                        job_id,
                        chunk_id,
                        job_id,
                    )

            if documentation_chunks:
                logger.info(
                    "[Scrape] Job %s: Saving %s chunks to session",
                    job_id,
                    len(documentation_chunks),
                )

                # Create documentation items in DB and update chunks with DB IDs
                saved_chunks_count = 0
                for documentation_chunk in documentation_chunks:
                    chunk_id = await doc_repo.create_documentation_item(
                        session_id=session_id,
                        source="scraper",
                        original_job_id=job_id,
                        content=documentation_chunk.content,
                        doc_id=documentation_chunk.doc_id,
                        url=documentation_chunk.url,
                        summary=documentation_chunk.summary,
                        metadata=documentation_chunk.metadata,
                    )
                    if chunk_id:
                        saved_chunks_count += 1
                    await write_batch.record_write()
                await write_batch.commit_pending()

                logger.info(
                    "[Scrape] Job %s: Saved %s chunks to session",
                    job_id,
                    saved_chunks_count,
                )
            else:
                await write_batch.commit_pending()

            doc_rows_for_export = await doc_repo.get_scraped_documentation_items_for_export_by_job(
                session_id,
                job_id,
            )

    grouped_documentations = build_group_documentation_response(doc_rows_for_export)
    result = ScrapeResult(
        finish_reason=finish_reason,
        saved_documentations_count=len(grouped_documentations) if session_id else len(scheduled_documentations),
        saved_chunks_count=len(doc_rows_for_export) if session_id else len(documentation_chunks),
        saved_documentations=grouped_documentations,
    )

    logger.info(
        "[Scrape] Job %s completed with reason '%s' with %s irrelevant links",
        job_id,
        finish_reason,
        len(irrelevant_links),
    )

    return result


async def fetch_relevant_documentation(
    scrape_request: ScrapeJobInput,
    session_id: Optional[UUID] = None,
    *,
    job_id: UUID,
) -> ScrapeResult:
    """
    Async entrypoint used by the router. Runs the async scrape workflow directly.
    """
    return await _run_scrape_async(scrape_request, job_id=job_id, session_id=session_id)
