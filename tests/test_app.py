"""
Test suite for Archive File Extractor Service.

Unit tests  — mock app.database.engine and app.database.db_session so
              no live database or Docker is needed.
Integration — auto-skipped unless the Docker stack answers on port 8081.
"""

import io
import re
import time
import zipfile
from datetime import datetime, timezone
from http import HTTPStatus
from unittest.mock import MagicMock, patch

import pytest
import requests as req

from app import create_app
from app.extractor import walk_archive

# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _make_nested_zip() -> io.BytesIO:
    """Return an in-memory nested ZIP.

    Structure::

        outer.zip
        ├── root.json           ← matches **/*.json  (depth 0)
        ├── ignore.txt          ← must NOT match
        └── inner.zip
            └── data/
                └── config.json ← matches **/*.json  (depth 1)
    """
    inner_buf = io.BytesIO()
    with zipfile.ZipFile(inner_buf, "w") as zf:
        zf.writestr("data/config.json", '{"key": "value"}')
        zf.writestr("data/ignore.log", "not a match")
    inner_buf.seek(0)

    outer_buf = io.BytesIO()
    with zipfile.ZipFile(outer_buf, "w") as zf:
        zf.writestr("root.json", '{"root": true}')
        zf.writestr("ignore.txt", "skip me")
        zf.writestr("inner.zip", inner_buf.read())
    outer_buf.seek(0)
    return outer_buf


def _make_flat_zip(files: dict[str, str]) -> io.BytesIO:
    """Return an in-memory single-level ZIP from a {name: content} dict."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    buf.seek(0)
    return buf


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_session():
    """MagicMock that behaves like a SQLAlchemy Session."""
    session = MagicMock()
    session.get.return_value = None
    session.execute.return_value.scalars.return_value.all.return_value = []
    return session


@pytest.fixture(autouse=True)
def mock_db(mock_session):
    """Patch engine (non-None) and db_session for every unit test."""
    with patch("app.database.engine", MagicMock()):
        with patch("app.routes.engine", MagicMock()):
            with patch("app.routes.db_session") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=mock_session)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                yield mock_session


@pytest.fixture
def client(mock_db):
    """Flask test client with TESTING=True."""
    flask_app = create_app()
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# GET /health
# ---------------------------------------------------------------------------


class TestHealthEndpoint:
    def test_returns_200_when_db_is_reachable(self, client):
        response = client.get("/health")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["status"] == "healthy"
        assert body["database"] == "connected"
        assert "active_threads" in body
        assert "process_id" in body
        assert "timestamp" in body

    def test_returns_503_when_no_engine(self, client):
        with patch("app.routes.engine", None):
            response = client.get("/health")
        assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        assert response.get_json()["status"] == "unhealthy"

    def test_returns_503_when_db_raises(self, client):
        with patch("app.routes.db_session", side_effect=Exception("timeout")):
            response = client.get("/health")
        assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


# ---------------------------------------------------------------------------
# POST /extractions
# ---------------------------------------------------------------------------


class TestSubmitExtraction:
    def test_missing_pattern_returns_400(self, client):
        data = {"archive": (io.BytesIO(b"data"), "test.zip")}
        response = client.post(
            "/extractions", data=data, content_type="multipart/form-data"
        )
        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert "pattern" in response.get_json()["error"].lower()

    def test_missing_archive_returns_400(self, client):
        response = client.post("/extractions", data={"pattern": "**/*.json"})
        assert response.status_code == HTTPStatus.BAD_REQUEST

    def test_blank_pattern_returns_400(self, client):
        zip_bytes = _make_flat_zip({"file.json": "{}"})
        data = {"archive": (zip_bytes, "test.zip"), "pattern": "   "}
        response = client.post(
            "/extractions", data=data, content_type="multipart/form-data"
        )
        assert response.status_code == HTTPStatus.BAD_REQUEST

    def test_invalid_url_scheme_returns_400(self, client):
        data = {"archive_url": "ftp://evil.example/archive.zip", "pattern": "*"}
        response = client.post("/extractions", data=data)
        assert response.status_code == HTTPStatus.BAD_REQUEST

    def test_valid_upload_returns_202_with_job_id(self, client):
        zip_bytes = _make_flat_zip({"file.json": "{}"})
        data = {"archive": (zip_bytes, "test.zip"), "pattern": "**/*.json"}
        response = client.post(
            "/extractions", data=data, content_type="multipart/form-data"
        )
        assert response.status_code == HTTPStatus.ACCEPTED
        body = response.get_json()
        assert "job_id" in body
        assert len(body["job_id"]) == 36

    def test_db_failure_returns_500(self, client):
        with patch("app.routes.db_session", side_effect=Exception("db down")):
            zip_bytes = _make_flat_zip({"file.json": "{}"})
            data = {"archive": (zip_bytes, "test.zip"), "pattern": "**/*.json"}
            response = client.post(
                "/extractions", data=data, content_type="multipart/form-data"
            )
        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR

    def test_valid_url_downloads_with_requests(self, client):
        data = {"archive_url": "https://example.com/archive.zip", "pattern": "**/*.json"}
        mock_response = MagicMock()
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_response.status_code = 200
        
        with patch("requests.get", return_value=mock_response) as mock_get:
            response = client.post("/extractions", data=data)
            assert response.status_code == HTTPStatus.ACCEPTED
            body = response.get_json()
            assert "job_id" in body
            
            mock_get.assert_called_once_with("https://example.com/archive.zip", timeout=30, stream=True)


# ---------------------------------------------------------------------------
# GET /extractions/<job_id>
# ---------------------------------------------------------------------------


class TestGetJobStatus:
    def test_unknown_job_returns_404(self, client, mock_db):
        mock_db.get.return_value = None
        response = client.get("/extractions/nonexistent-id")
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "not found" in response.get_json()["error"].lower()

    def test_known_job_returns_200_with_correct_fields(self, client, mock_db):
        now = datetime.now(timezone.utc)
        mock_job = MagicMock()
        mock_job.id = "test-uuid"
        mock_job.status = "completed"
        mock_job.submitted_at = now
        mock_job.completed_at = now
        mock_job.error = None
        mock_job.matches = 3
        mock_db.get.return_value = mock_job

        response = client.get("/extractions/test-uuid")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["job_id"] == "test-uuid"
        assert body["status"] == "completed"
        assert body["matches"] == 3
        assert body["error"] is None


# ---------------------------------------------------------------------------
# GET /extractions/<job_id>/results
# ---------------------------------------------------------------------------


class TestGetJobResults:
    def test_results_returned_with_correct_keys(self, client, mock_db):
        now = datetime.now(timezone.utc)
        mock_file = MagicMock()
        mock_file.full_path = "outer.zip/file.json"
        mock_file.file_name = "file.json"
        mock_file.size = 128
        mock_file.nesting_depth = 0
        mock_file.extracted_at = now
        mock_file.source_archive_name = "outer.zip"
        mock_db.execute.return_value.scalars.return_value.all.return_value = [mock_file]

        response = client.get("/extractions/test-uuid/results")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["job_id"] == "test-uuid"
        assert body["limit"] == 10
        assert body["offset"] == 0
        assert len(body["results"]) == 1
        row = body["results"][0]
        assert row["file_name"] == "file.json"
        assert row["nesting_depth"] == 0

    def test_pagination_params_honoured(self, client, mock_db):
        mock_db.execute.return_value.scalars.return_value.all.return_value = []
        response = client.get("/extractions/test-uuid/results?limit=5&offset=20")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["limit"] == 5
        assert body["offset"] == 20


# ---------------------------------------------------------------------------
# walk_archive (unit — no DB needed)
# ---------------------------------------------------------------------------


class TestWalkArchive:
    def test_yields_matches_from_valid_zip(self, tmp_path):
        zip_path = tmp_path / "test.zip"
        zip_path.write_bytes(
            _make_flat_zip({"hello.json": '{"x":1}', "skip.txt": "x"}).read()
        )
        now = datetime.now(timezone.utc)

        results = list(
            walk_archive(
                str(zip_path),
                "test.zip",
                0,
                "**/*.json",
                "job-1",
                "test.zip",
                now,
            )
        )
        assert len(results) == 1
        assert results[0].file_name == "hello.json"
        assert results[0].nesting_depth == 0

    def test_raises_for_corrupt_archive(self, tmp_path):
        bad = tmp_path / "bad.zip"
        bad.write_text("not an archive")
        now = datetime.now(timezone.utc)

        with pytest.raises(ValueError, match="Unsupported or corrupt"):
            list(walk_archive(str(bad), "bad.zip", 0, "*", "job-1", "bad.zip", now))

    def test_descends_into_nested_zip(self, tmp_path):
        zip_path = tmp_path / "outer.zip"
        zip_path.write_bytes(_make_nested_zip().read())
        now = datetime.now(timezone.utc)

        results = list(
            walk_archive(
                str(zip_path),
                "outer.zip",
                0,
                "**/*.json",
                "job-1",
                "outer.zip",
                now,
            )
        )
        by_name = {r.file_name: r for r in results}
        assert "root.json" in by_name
        assert "config.json" in by_name
        assert by_name["root.json"].nesting_depth == 0
        assert by_name["config.json"].nesting_depth == 1

    def test_walk_archive_raises_on_invalid_pattern(self, tmp_path):
        zip_path = tmp_path / "test.zip"
        zip_path.write_bytes(
            _make_flat_zip({"hello.json": '{"x":1}'}).read()
        )
        now = datetime.now(timezone.utc)

        with patch("app.extractor.re_compile", side_effect=re.error("bad regex")):
            with pytest.raises(ValueError, match="Invalid search pattern"):
                list(
                    walk_archive(
                        str(zip_path),
                        "test.zip",
                        0,
                        "invalid_pattern",
                        "job-1",
                        "test.zip",
                        now,
                    )
                )

    def test_walk_archive_handles_nested_zip_failure_gracefully(self, tmp_path):
        inner_buf = io.BytesIO(b"corrupt nested zip data")
        outer_buf = io.BytesIO()
        with zipfile.ZipFile(outer_buf, "w") as zf:
            zf.writestr("root.json", '{"root": true}')
            zf.writestr("inner.zip", inner_buf.read())
            zf.writestr("sibling.json", '{"sibling": true}')
        outer_buf.seek(0)

        zip_path = tmp_path / "corrupt_nested.zip"
        zip_path.write_bytes(outer_buf.read())
        now = datetime.now(timezone.utc)

        results = list(
            walk_archive(
                str(zip_path),
                "corrupt_nested.zip",
                0,
                "**/*.json",
                "job-1",
                "corrupt_nested.zip",
                now,
            )
        )
        names = {r.file_name for r in results}
        assert "root.json" in names
        assert "sibling.json" in names


# ---------------------------------------------------------------------------
# Integration tests — skipped unless Docker stack is running on port 8081
# ---------------------------------------------------------------------------


class TestIntegration:
    BASE_URL = "http://localhost:8081"

    @pytest.fixture(autouse=True)
    def require_docker_stack(self):
        """Skip all tests in this class if the service is unreachable."""
        try:
            r = req.get(f"{self.BASE_URL}/health", timeout=3)
            if r.status_code != 200:
                pytest.skip("Docker stack not running")
        except Exception:
            pytest.skip("Docker stack not running")

    def _poll_until_done(self, job_id: str, max_seconds: int = 10) -> dict:
        for _ in range(max_seconds * 2):
            status = req.get(f"{self.BASE_URL}/extractions/{job_id}").json()
            if status["status"] in ("completed", "failed"):
                return status
            time.sleep(0.5)
        return status

    def test_health_check(self):
        res = req.get(f"{self.BASE_URL}/health")
        assert res.status_code == 200
        assert res.json()["status"] == "healthy"

    def test_full_nested_extraction_flow(self):
        res = req.post(
            f"{self.BASE_URL}/extractions",
            files={"archive": ("nested.zip", _make_nested_zip(), "application/zip")},
            data={"pattern": "**/*.json"},
        )
        assert res.status_code == 202
        job_id = res.json()["job_id"]

        status = self._poll_until_done(job_id)
        assert status["status"] == "completed", status.get("error")
        assert status["matches"] == 2

        results = req.get(
            f"{self.BASE_URL}/extractions/{job_id}/results?limit=10&offset=0"
        ).json()
        by_name = {r["full_path"]: r for r in results["results"]}

        root = next((v for k, v in by_name.items() if k.endswith("root.json")), None)
        assert root is not None and root["nesting_depth"] == 0

        cfg = next((v for k, v in by_name.items() if k.endswith("config.json")), None)
        assert cfg is not None and cfg["nesting_depth"] == 1

    def test_pagination_works(self):
        res = req.post(
            f"{self.BASE_URL}/extractions",
            files={"archive": ("pg.zip", _make_nested_zip(), "application/zip")},
            data={"pattern": "**/*.json"},
        )
        job_id = res.json()["job_id"]
        self._poll_until_done(job_id)

        p1 = req.get(
            f"{self.BASE_URL}/extractions/{job_id}/results?limit=1&offset=0"
        ).json()
        p2 = req.get(
            f"{self.BASE_URL}/extractions/{job_id}/results?limit=1&offset=1"
        ).json()
        assert len(p1["results"]) == 1
        assert len(p2["results"]) == 1

    def test_corrupt_archive_marks_job_failed(self):
        res = req.post(
            f"{self.BASE_URL}/extractions",
            files={
                "archive": ("bad.zip", io.BytesIO(b"not an archive"), "application/zip")
            },
            data={"pattern": "*"},
        )
        assert res.status_code == 202
        job_id = res.json()["job_id"]
        status = self._poll_until_done(job_id, max_seconds=5)
        assert status["status"] == "failed"

    def test_unknown_job_id_returns_404(self):
        res = req.get(
            f"{self.BASE_URL}/extractions/00000000-0000-0000-0000-000000000000"
        )
        assert res.status_code == 404
