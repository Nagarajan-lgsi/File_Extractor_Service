import ipaddress
import logging
import os
import re
import socket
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
from app.database import dbSession, getEngine
from app.models import ExtractedFile, Job
from app.tasks import processExtractionJob

log = logging.getLogger(__name__)

bp = Blueprint("api", __name__)

_SAFE_URL_SCHEMES: frozenset[str] = frozenset({"http", "https"})


def isValidJobId(job_id: str) -> bool:
    return bool(re.match(r"^[a-zA-Z0-9_-]{1,36}$", job_id))


def isSafeHost(host: str) -> bool:
    try:
        addr_infos = socket.getaddrinfo(host, None)
        for _, _, _, _, sockaddr in addr_infos:
            ip_str = sockaddr[0]
            if "%" in ip_str:
                ip_str = ip_str.split("%", 1)[0]
            ip = ipaddress.ip_address(ip_str)
            if (
                ip.is_private
                or ip.is_loopback
                or ip.is_link_local
                or ip.is_multicast
                or ip.is_reserved
            ):
                return False
        return True
    except Exception:
        return False


def isValidArchiveUrl(url: str) -> bool:
    try:
        parsed = urlparse(url)
        if parsed.scheme not in _SAFE_URL_SCHEMES or not parsed.netloc:
            return False
        host = parsed.hostname
        if not host:
            return False
        return isSafeHost(host)
    except Exception:
        return False


def parseIntArg(name: str, default_val: int, min_val: int | None = None, max_val: int | None = None) -> tuple[int, tuple | None]:
    val_raw = request.args.get(name)
    if val_raw is None:
        return default_val, None
    try:
        val = int(val_raw)
        if min_val is not None and val < min_val:
            limit_word = "non-negative" if min_val == 0 else "positive" if min_val == 1 else f"at least {min_val}"
            return 0, (
                jsonify({"error": f"{name.capitalize()} must be a {limit_word} integer"}),
                HTTPStatus.BAD_REQUEST,
            )
        if max_val is not None and val > max_val:
            val = max_val
        return val, None
    except ValueError:
        return 0, (
            jsonify({"error": f"{name.capitalize()} must be a valid integer"}),
            HTTPStatus.BAD_REQUEST,
        )


@bp.route("/health", methods=["GET"])
def healthCheck():
    engine = getEngine()
    if engine is None:
        return (
            jsonify({"status": "unhealthy", "error": "No database engine"}),
            HTTPStatus.SERVICE_UNAVAILABLE,
        )
    try:
        with dbSession() as session:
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
def submitExtraction():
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

    if archive_url and not isValidArchiveUrl(archive_url):
        return (
            jsonify({"error": "archive_url must be a valid http/https URL"}),
            HTTPStatus.BAD_REQUEST,
        )

    job_id = str(uuid.uuid4())

    try:
        with dbSession() as session:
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


    tmp_path = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp()
        os.close(tmp_fd)
        if archive_file:
            source_name = os.path.basename(archive_file.filename) or "uploaded_archive"
            archive_file.save(tmp_path)
        else:
            parsed_url = urlparse(archive_url)
            source_name = os.path.basename(parsed_url.path) or "downloaded_archive"
            with requests.get(archive_url, timeout=30, stream=True) as response:
                response.raise_for_status()
                with open(tmp_path, "wb") as f:
                    for chunk in response.iter_content(chunk_size=1 << 20):
                        if chunk:
                            f.write(chunk)
    except Exception as exc:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return (
            jsonify({"error": f"Failed to read archive: {exc}"}),
            HTTPStatus.BAD_REQUEST,
        )

    app = current_app._get_current_object()
    current_app.executor.submit(
        processExtractionJob, app, job_id, tmp_path, source_name, pattern
    )
    log.info(
        "[job=%s] Queued — pattern='%s' source='%s'",
        job_id,
        pattern,
        source_name,
    )
    return jsonify({"job_id": job_id}), HTTPStatus.ACCEPTED


@bp.route("/extractions/<job_id>", methods=["GET"])
def getJobStatus(job_id: str):
    if not isValidJobId(job_id):
        return jsonify({"error": "Job not found"}), HTTPStatus.NOT_FOUND

    try:
        with dbSession() as session:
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
def getJobResults(job_id: str):
    if not isValidJobId(job_id):
        return jsonify({"error": "Job not found"}), HTTPStatus.NOT_FOUND

    page_limit, err = parseIntArg("limit", DEFAULT_PAGE_LIMIT, min_val=1, max_val=100)
    if err:
        return err

    page_offset, err = parseIntArg("offset", 0, min_val=0)
    if err:
        return err

    try:
        with dbSession() as session:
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
