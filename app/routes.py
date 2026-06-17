"""Flask Blueprint — all HTTP route handlers.

NON-FUNCTIONAL EXPECTATIONS:
1. Clear Error Handling:
   - Returns appropriate HTTP status codes (400 for bad request/invalid URLs/missing patterns, 
     404 for missing jobs, 500/503 for database failures).
   - Prevents resource leaks by unlinking temp files in try-except/finally blocks.
   - Hides database details/internal credentials from client-facing error payloads.
2. Structured Logging:
   - Uses `[job=%s]` prefix format for all job-related logs, enabling easy tracing and
     troubleshooting of background executions.
"""

import logging
import os
import tempfile
import time
import uuid
from datetime import datetime, timezone
from http import HTTPStatus
from urllib.parse import urlparse

from flask import Blueprint, current_app, jsonify, request
import requests
from sqlalchemy import select, text

from app.config import DEFAULT_PAGE_LIMIT
from app.database import db_session, engine
from app.models import ExtractedFile, Job
from app.tasks import process_extraction_job

log = logging.getLogger(__name__)

bp = Blueprint("api", __name__)

# Only http/https URLs are accepted for archive_url to prevent SSRF.
_SAFE_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})


def _is_valid_archive_url(url: str) -> bool:
    """Return True only if *url* uses an allowed scheme and has a host."""
    try:
        parsed = urlparse(url)
        return parsed.scheme in _SAFE_URL_SCHEMES and bool(parsed.netloc)
    except Exception:
        return False


@bp.route("/health", methods=["GET"])
def health_check():
    """Liveness and readiness probe.

    Returns 200 if the database responds to a ping, 503 otherwise.
    Does not expose internal error details to the caller.
    """
    if engine is None:
        return (
            jsonify({"status": "unhealthy", "error": "No database engine"}),
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    try:
        with db_session() as session:
            session.execute(text("SELECT 1"))
        active_threads = len(current_app.executor._threads)
        return (
            jsonify(
                {
                    "status": "healthy",
                    "database": "connected",
                    "active_threads": active_threads,
                    "process_id": os.getpid(),
                    "timestamp": time.time(),
                }
            ),
            HTTPStatus.OK,
        )
    except Exception:
        log.exception("Health check DB query failed")
        return (
            jsonify({"status": "unhealthy", "error": "Database unreachable"}),
            HTTPStatus.SERVICE_UNAVAILABLE,
        )


@bp.route("/extractions", methods=["POST"])
def submit_extraction():
    """Submit a new archive extraction job (non-blocking).

    ASYNCHRONOUS JOB PROCESSING:
    Submitting a job does not block the HTTP request. The archive is stored as a temp 
    file, a 'pending' Job record is created in the database, and the extraction is 
    submitted to a background worker pool (`ThreadPoolExecutor`). The endpoint returns
    a 202 ACCEPTED status code immediately with a UUID (`job_id`). The client can query
    job progress at the status endpoint.

    Accepts ``multipart/form-data`` with:

    - ``archive``: uploaded file (preferred — no outbound network needed)
    - ``archive_url``: HTTP/HTTPS URL (convenience for scripted pipelines)
    - ``pattern``: glob string, required (e.g. ``**/*.json``)

    Returns 202 Accepted with ``{"job_id": "<uuid>"}``.
    """
    pattern = request.form.get("pattern", "").strip()
    if not pattern:
        return (
            jsonify({"error": "A search pattern is required"}),
            HTTPStatus.BAD_REQUEST,
        )

    archive_file = request.files.get("archive")
    archive_url = request.form.get("archive_url", "").strip()

    if not archive_file and not archive_url:
        return (
            jsonify({"error": "Provide either an 'archive' file or 'archive_url'"}),
            HTTPStatus.BAD_REQUEST,
        )

    if archive_url and not _is_valid_archive_url(archive_url):
        return (
            jsonify({"error": "archive_url must be a valid http/https URL"}),
            HTTPStatus.BAD_REQUEST,
        )

    job_id = str(uuid.uuid4())

    try:
        with db_session() as session:
            session.add(
                Job(
                    id=job_id,
                    status="pending",
                    submitted_at=datetime.now(timezone.utc),
                    matches=0,
                )
            )
    except Exception:
        log.exception("Failed to create job record for job_id=%s", job_id)
        return (
            jsonify({"error": "Failed to initialise job in database"}),
            HTTPStatus.INTERNAL_SERVER_ERROR,
        )

    # Save archive to a temp file; the worker deletes it after processing.
    tmp_fd, tmp_path = tempfile.mkstemp()
    os.close(tmp_fd)

    try:
        if archive_file:
            source_name = os.path.basename(archive_file.filename) or "uploaded_archive"
            archive_file.save(tmp_path)
        else:
            parsed_url = urlparse(archive_url)
            source_name = os.path.basename(parsed_url.path) or "downloaded_archive"
            response = requests.get(archive_url, timeout=30, stream=True)
            response.raise_for_status()
            with open(tmp_path, "wb") as f:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    if chunk:
                        f.write(chunk)
    except Exception as exc:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        return (
            jsonify({"error": f"Failed to read archive: {exc}"}),
            HTTPStatus.BAD_REQUEST,
        )

    current_app.executor.submit(
        process_extraction_job, job_id, tmp_path, source_name, pattern
    )
    log.info(
        "[job=%s] Queued — pattern='%s' source='%s'",
        job_id,
        pattern,
        source_name,
    )
    return jsonify({"job_id": job_id}), HTTPStatus.ACCEPTED


@bp.route("/extractions/<job_id>", methods=["GET"])
def get_job_status(job_id: str):
    """Return status and summary for a single extraction job.

    ASYNCHRONOUS JOB STATUS QUERY:
    Provides progress querying for asynchronously running background jobs. Clients poll 
    this endpoint to check job state (pending, running, completed, failed) and matches.
    """
    try:
        with db_session() as session:
            job = session.get(Job, job_id)
    except Exception:
        log.exception("DB error fetching job status for job_id=%s", job_id)
        return (
            jsonify({"error": "Database error"}),
            HTTPStatus.INTERNAL_SERVER_ERROR,
        )

    if job is None:
        return jsonify({"error": "Job not found"}), HTTPStatus.NOT_FOUND

    return (
        jsonify(
            {
                "job_id": job.id,
                "status": job.status,
                "submitted_at": job.submitted_at,
                "completed_at": job.completed_at,
                "error": job.error,
                "matches": job.matches,
            }
        ),
        HTTPStatus.OK,
    )


@bp.route("/extractions/<job_id>/results", methods=["GET"])
def get_job_results(job_id: str):
    """Return a paginated list of matched files for a job.

    Query parameters:
        limit (int): Max results per page (default 10).
        offset (int): Number of rows to skip (default 0).
    """
    page_limit = request.args.get("limit", DEFAULT_PAGE_LIMIT, type=int)
    page_offset = request.args.get("offset", 0, type=int)

    try:
        with db_session() as session:
            stmt = (
                select(ExtractedFile)
                .where(ExtractedFile.job_id == job_id)
                .order_by(ExtractedFile.id)
                .limit(page_limit)
                .offset(page_offset)
            )
            matched_files = session.execute(stmt).scalars().all()
    except Exception:
        log.exception("DB error fetching results for job_id=%s", job_id)
        return (
            jsonify({"error": "Database error"}),
            HTTPStatus.INTERNAL_SERVER_ERROR,
        )

    return (
        jsonify(
            {
                "job_id": job_id,
                "limit": page_limit,
                "offset": page_offset,
                "results": [
                    {
                        "full_path": f.full_path,
                        "file_name": f.file_name,
                        "size": f.size,
                        "nesting_depth": f.nesting_depth,
                        "extracted_at": f.extracted_at,
                        "source_archive_name": f.source_archive_name,
                    }
                    for f in matched_files
                ],
            }
        ),
        HTTPStatus.OK,
    )
