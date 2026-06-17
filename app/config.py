"""Application configuration loaded from environment variables."""

import os
from urllib.parse import quote_plus

from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "5432")
DB_NAME = os.environ.get("DB_NAME", "archive_service_db")
DB_USER = os.environ.get("DB_USER", "archive_service_user")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "Secur3_Arch1v3_2026!")
DB_TABLE = os.environ.get("DB_TABLE", "archive_matches")
JOBS_TABLE = os.environ.get("JOBS_TABLE", "archive_jobs")

# Password is URL-encoded to handle special characters safely.
DATABASE_URL = (
    "postgresql+psycopg2://"
    f"{quote_plus(DB_USER)}:{quote_plus(DB_PASSWORD)}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

# ---------------------------------------------------------------------------
# Service
# ---------------------------------------------------------------------------
# Use the environment variable if set; otherwise, dynamically determine a
# sensible default based on the system's CPU cores (cores + 4 for I/O tasks).
_default_concurrency = str(min(32, (os.cpu_count() or 1) + 4))
CONCURRENCY = int(os.environ.get("CONCURRENCY", _default_concurrency))
PORT = int(os.environ.get("PORT", "8080"))

# Maximum multipart upload size (512 MiB).
MAX_UPLOAD_BYTES = 512 * 1024 * 1024

# ---------------------------------------------------------------------------
# Archive safety
# ---------------------------------------------------------------------------
# Hard cap on recursive archive nesting to prevent zip-bomb-style loops.
MAX_NESTING_DEPTH = 10

# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------
DEFAULT_PAGE_LIMIT = 10

# ---------------------------------------------------------------------------
# Database batching
# ---------------------------------------------------------------------------
# Number of match rows inserted per DB round-trip.
DB_INSERT_BATCH_SIZE = 500
