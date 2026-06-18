import os
from urllib.parse import quote_plus

from dotenv import load_dotenv

load_dotenv()

# Database
DB_HOST = os.environ.get("DB_HOST", "localhost")
DB_PORT = os.environ.get("DB_PORT", "5432")
DB_NAME = os.environ.get("DB_NAME", "archive_service_db")
DB_USER = os.environ.get("DB_USER", "archive_service_user")
DB_PASSWORD = os.environ.get("DB_PASSWORD", "Secur3_Arch1v3_2026!")
DB_TABLE = os.environ.get("DB_TABLE", "archive_matches")
JOBS_TABLE = os.environ.get("JOBS_TABLE", "archive_jobs")


DATABASE_URL = (
    "postgresql+psycopg2://"
    f"{quote_plus(DB_USER)}:{quote_plus(DB_PASSWORD)}"
    f"@{DB_HOST}:{DB_PORT}/{DB_NAME}"
)

# Service

_default_concurrency = str(min(32, (os.cpu_count() or 1) + 4))
CONCURRENCY = int(os.environ.get("CONCURRENCY", _default_concurrency))
PORT = int(os.environ.get("PORT", "8080"))


MAX_UPLOAD_BYTES = 512 * 1024 * 1024

# Archive safety

MAX_NESTING_DEPTH = 10

# Pagination
DEFAULT_PAGE_LIMIT = 10

# Database batching

DB_INSERT_BATCH_SIZE = 500
