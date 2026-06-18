import io
import re
import time
import zipfile
from datetime import datetime, timezone
from http import HTTPStatus
from unittest.mock import MagicMock, patch

import pytest
import requests as req

from app import createApp
from app.extractor import walkArchive


def makeNestedZip() -> io.BytesIO:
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


def makeFlatZip(files: dict[str, str]) -> io.BytesIO:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in files.items():
            zf.writestr(name, content)
    buf.seek(0)
    return buf


# Fixtures


@pytest.fixture
def mockSession():
    session = MagicMock()
    session.get.return_value = None
    session.execute.return_value.scalars.return_value.all.return_value = []
    return session


@pytest.fixture(autouse=True)
def mockDb(mockSession):
    with patch("app.database.getEngine", return_value=MagicMock()):
        with patch("app.routes.getEngine", return_value=MagicMock()):
            with patch("app.routes.dbSession") as mock_ctx:
                mock_ctx.return_value.__enter__ = MagicMock(return_value=mockSession)
                mock_ctx.return_value.__exit__ = MagicMock(return_value=False)
                yield mockSession


@pytest.fixture
def client(mockDb):
    flask_app = createApp()
    flask_app.config["TESTING"] = True
    with flask_app.test_client() as test_client:
        yield test_client


# Health check tests


class TestHealthEndpoint:
    def testReturns200WhenDbIsReachable(self, client):
        response = client.get("/health")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["status"] == "healthy"
        assert body["database"] == "connected"
        assert "active_threads" in body
        assert "process_id" in body
        assert "timestamp" in body

    def testReturns503WhenNoEngine(self, client):
        with patch("app.routes.getEngine", return_value=None):
            response = client.get("/health")
        assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE
        assert response.get_json()["status"] == "unhealthy"

    def testReturns503WhenDbRaises(self, client):
        with patch("app.routes.dbSession", side_effect=Exception("timeout")):
            response = client.get("/health")
        assert response.status_code == HTTPStatus.SERVICE_UNAVAILABLE


# Extraction tests


class TestSubmitExtraction:
    def testMissingPatternReturns400(self, client):
        data = {"archive": (io.BytesIO(b"data"), "test.zip")}
        response = client.post(
            "/extractions", data=data, content_type="multipart/form-data"
        )
        assert response.status_code == HTTPStatus.BAD_REQUEST
        assert "pattern" in response.get_json()["error"].lower()

    def testMissingArchiveReturns400(self, client):
        response = client.post("/extractions", data={"pattern": "**/*.json"})
        assert response.status_code == HTTPStatus.BAD_REQUEST

    def testBlankPatternReturns400(self, client):
        zip_bytes = makeFlatZip({"file.json": "{}"})
        data = {"archive": (zip_bytes, "test.zip"), "pattern": "   "}
        response = client.post(
            "/extractions", data=data, content_type="multipart/form-data"
        )
        assert response.status_code == HTTPStatus.BAD_REQUEST

    def testInvalidUrlSchemeReturns400(self, client):
        data = {"archive_url": "ftp://evil.example/archive.zip", "pattern": "*"}
        response = client.post("/extractions", data=data)
        assert response.status_code == HTTPStatus.BAD_REQUEST

    def testValidUploadReturns202WithJobId(self, client):
        zip_bytes = makeFlatZip({"file.json": "{}"})
        data = {"archive": (zip_bytes, "test.zip"), "pattern": "**/*.json"}
        response = client.post(
            "/extractions", data=data, content_type="multipart/form-data"
        )
        assert response.status_code == HTTPStatus.ACCEPTED
        body = response.get_json()
        assert "job_id" in body
        assert len(body["job_id"]) == 36

    def testDbFailureReturns500(self, client):
        with patch("app.routes.dbSession", side_effect=Exception("db down")):
            zip_bytes = makeFlatZip({"file.json": "{}"})
            data = {"archive": (zip_bytes, "test.zip"), "pattern": "**/*.json"}
            response = client.post(
                "/extractions", data=data, content_type="multipart/form-data"
            )
        assert response.status_code == HTTPStatus.INTERNAL_SERVER_ERROR

    def testValidUrlDownloadsWithRequests(self, client):
        data = {"archive_url": "https://example.com/archive.zip", "pattern": "**/*.json"}
        mock_response = MagicMock()
        mock_response.iter_content.return_value = [b"chunk1", b"chunk2"]
        mock_response.status_code = HTTPStatus.OK
        
        with patch("requests.get", return_value=mock_response) as mock_get:
            with patch("app.routes.isSafeHost", return_value=True):
                response = client.post("/extractions", data=data)
                assert response.status_code == HTTPStatus.ACCEPTED
                body = response.get_json()
                assert "job_id" in body
                
                mock_get.assert_called_once_with("https://example.com/archive.zip", timeout=30, stream=True)


# Job status tests


class TestGetJobStatus:
    def testUnknownJobReturns404(self, client, mockDb):
        mockDb.get.return_value = None
        response = client.get("/extractions/nonexistent-id")
        assert response.status_code == HTTPStatus.NOT_FOUND
        assert "not found" in response.get_json()["error"].lower()

    def testKnownJobReturns200WithCorrectFields(self, client, mockDb):
        now = datetime.now(timezone.utc)
        mock_job = MagicMock()
        mock_job.id = "test-uuid"
        mock_job.status = "completed"
        mock_job.submitted_at = now
        mock_job.completed_at = now
        mock_job.error = None
        mock_job.matches = 3
        mockDb.get.return_value = mock_job

        response = client.get("/extractions/test-uuid")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["job_id"] == "test-uuid"
        assert body["status"] == "completed"
        assert body["matches"] == 3
        assert body["error"] is None


# Results tests


class TestGetJobResults:
    def testResultsReturnedWithCorrectKeys(self, client, mockDb):
        now = datetime.now(timezone.utc)
        mock_file = MagicMock()
        mock_file.full_path = "outer.zip/file.json"
        mock_file.file_name = "file.json"
        mock_file.size = 128
        mock_file.nesting_depth = 0
        mock_file.extracted_at = now
        mock_file.source_archive_name = "outer.zip"
        mockDb.execute.return_value.scalars.return_value.all.return_value = [mock_file]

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

    def testPaginationParamsHonoured(self, client, mockDb):
        mockDb.execute.return_value.scalars.return_value.all.return_value = []
        response = client.get("/extractions/test-uuid/results?limit=5&offset=20")
        assert response.status_code == HTTPStatus.OK
        body = response.get_json()
        assert body["limit"] == 5
        assert body["offset"] == 20


# Archive walk tests


class TestWalkArchive:
    def testYieldsMatchesFromValidZip(self, tmp_path):
        zip_path = tmp_path / "test.zip"
        zip_path.write_bytes(
            makeFlatZip({"hello.json": '{"x":1}', "skip.txt": "x"}).read()
        )
        now = datetime.now(timezone.utc)

        results = list(
            walkArchive(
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

    def testRaisesForCorruptArchive(self, tmp_path):
        bad = tmp_path / "bad.zip"
        bad.write_text("not an archive")
        now = datetime.now(timezone.utc)

        with pytest.raises(ValueError, match="Unsupported or corrupt"):
            list(walkArchive(str(bad), "bad.zip", 0, "*", "job-1", "bad.zip", now))

    def testDescendsIntoNestedZip(self, tmp_path):
        zip_path = tmp_path / "outer.zip"
        zip_path.write_bytes(makeNestedZip().read())
        now = datetime.now(timezone.utc)

        results = list(
            walkArchive(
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

    def testWalkArchiveRaisesOnInvalidPattern(self, tmp_path):
        zip_path = tmp_path / "test.zip"
        zip_path.write_bytes(
            makeFlatZip({"hello.json": '{"x":1}'}).read()
        )
        now = datetime.now(timezone.utc)

        with patch("app.extractor.reCompile", side_effect=re.error("bad regex")):
            with pytest.raises(ValueError, match="Invalid search pattern"):
                list(
                    walkArchive(
                        str(zip_path),
                        "test.zip",
                        0,
                        "invalid_pattern",
                        "job-1",
                        "test.zip",
                        now,
                    )
                )

    def testWalkArchiveHandlesNestedZipFailureGracefully(self, tmp_path):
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
            walkArchive(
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


# Integration tests


class TestIntegration:
    BASE_URL = "http://localhost:8081"

    @pytest.fixture(autouse=True)
    def requireDockerStack(self):
        try:
            r = req.get(f"{self.BASE_URL}/health", timeout=3)
            if r.status_code != HTTPStatus.OK:
                pytest.skip("Docker stack not running")
        except Exception:
            pytest.skip("Docker stack not running")

    def pollUntilDone(self, job_id: str, max_seconds: int = 10) -> dict:
        for _ in range(max_seconds * 2):
            status = req.get(f"{self.BASE_URL}/extractions/{job_id}").json()
            if status["status"] in ("completed", "failed"):
                return status
            time.sleep(0.5)
        return status

    def testHealthCheck(self):
        res = req.get(f"{self.BASE_URL}/health")
        assert res.status_code == HTTPStatus.OK
        assert res.json()["status"] == "healthy"

    def testFullNestedExtractionFlow(self):
        res = req.post(
            f"{self.BASE_URL}/extractions",
            files={"archive": ("nested.zip", makeNestedZip(), "application/zip")},
            data={"pattern": "**/*.json"},
        )
        assert res.status_code == HTTPStatus.ACCEPTED
        job_id = res.json()["job_id"]

        status = self.pollUntilDone(job_id)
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

    def testPaginationWorks(self):
        res = req.post(
            f"{self.BASE_URL}/extractions",
            files={"archive": ("pg.zip", makeNestedZip(), "application/zip")},
            data={"pattern": "**/*.json"},
        )
        job_id = res.json()["job_id"]
        self.pollUntilDone(job_id)

        p1 = req.get(
            f"{self.BASE_URL}/extractions/{job_id}/results?limit=1&offset=0"
        ).json()
        p2 = req.get(
            f"{self.BASE_URL}/extractions/{job_id}/results?limit=1&offset=1"
        ).json()
        assert len(p1["results"]) == 1
        assert len(p2["results"]) == 1

    def testCorruptArchiveMarksJobFailed(self):
        res = req.post(
            f"{self.BASE_URL}/extractions",
            files={
                "archive": ("bad.zip", io.BytesIO(b"not an archive"), "application/zip")
            },
            data={"pattern": "*"},
        )
        assert res.status_code == HTTPStatus.ACCEPTED
        job_id = res.json()["job_id"]
        status = self.pollUntilDone(job_id, max_seconds=5)
        assert status["status"] == "failed"

    def testUnknownJobIdReturns404(self):
        res = req.get(
            f"{self.BASE_URL}/extractions/00000000-0000-0000-0000-000000000000"
        )
        assert res.status_code == HTTPStatus.NOT_FOUND
