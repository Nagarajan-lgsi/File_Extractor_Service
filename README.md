# Archive File Extractor Service

The Archive File Extractor Service is a high-performance HTTP API packaged as a Docker container. It accepts archive files and glob search patterns, recursively scans for matching files (including deep within nested archives), and stores the resulting metadata into a PostgreSQL database.

---

## How to Build and Run

### Option 1: Docker Compose (Recommended)
This approach spins up both the API service (exposed on port **8081**) and a localized PostgreSQL database (exposed on port **5433**) with automated table migrations.

1. **Build the images** (execute this after making code changes):
   ```cmd
   docker-compose build
   ```
2. **Spin up the infrastructure** in the background:
   ```cmd
   docker-compose up -d
   ```
3. **Stream live container logs**:
   ```cmd
   docker-compose logs -f
   ```
4. **Restart the API and DB services**:
   ```cmd
   docker-compose restart
   ```
5. **Stop services** without removing resources:
   ```cmd
   docker-compose stop
   ```
6. **Tear down infrastructure completely** (wipes ephemeral state):
   ```cmd
   docker-compose down
   ```

### Option 2: Standalone Docker Container
If you manage an external PostgreSQL database engine (such as a local database or a cloud database instance), you can run the application as an isolated container by injecting the database credentials via environment variables.

**1. Initialize the Database Schema**
Before running the container, you must run the [init.sql](docker/init.sql) script against your database to set up the necessary tables.
For example, to run it against a local PostgreSQL server on Windows (CMD):
```cmd
set "PGPASSWORD=your_password"
"C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres -d postgres -f docker/init.sql
```

**2. Build the Application Image**
```cmd
docker build -t archive-extractor .
```

**3. Run the Container**
* **Connecting to a Cloud/External Database**:
  ```cmd
  docker run --rm -p 8081:8080 -e DB_HOST=your-db-host.com -e DB_PORT=5432 -e DB_NAME=your_db_name -e DB_USER=your_db_user -e DB_PASSWORD="your_password" -e DB_TABLE=archive_matches -e JOBS_TABLE=archive_jobs archive-extractor
  ```
* **Connecting to a Local Database on the Host Machine**:
  From inside the container on Windows, use `host.docker.internal` as the `DB_HOST` to reference the host's localhost database:
  ```cmd
  docker run --rm -p 8081:8080 --add-host=host.docker.internal:host-gateway -e DB_HOST=host.docker.internal -e DB_PORT=5432 -e DB_NAME=postgres -e DB_USER=postgres -e DB_PASSWORD="your_password" -e DB_TABLE=archive_matches -e JOBS_TABLE=archive_jobs archive-extractor
  ```

---

## API Reference

### 1. Health Check
Verifies connectivity to the API layer and the underlying PostgreSQL database.
* **Protocol**: `GET`
* **Endpoint**: `http://localhost:8081/health`

**Example Request**:
```cmd
curl.exe http://localhost:8081/health
```
**Example Response (200 OK)**:
```json
{
  "status": "healthy"
}
```

### 2. Submit an Extraction Job
Submits an archive file and a search glob pattern. Processing triggers asynchronously in the background. You can submit via a local multi-part file upload or pass a remote URL.
* **Protocol**: `POST`
* **Endpoint**: `http://localhost:8081/extractions`

**Variant A: Multipart File Upload**
```cmd
curl.exe -X POST http://localhost:8081/extractions -F "archive=@.\tests\fixtures\sample_nested.zip" -F "pattern=**/*.json"
```

**Variant B: Remote URL Target**
*(Note: Replace the placeholder URL below with a real remote archive URL when testing)*
```cmd
curl.exe -X POST http://localhost:8081/extractions -F "archive_url=https://example.com/archive.zip" -F "pattern=*.json"
```

**Example Response (202 Accepted)**:
```json
{
  "job_id": "4d074e47-9263-4175-8757-b081fed1ccd0"
}
```

### 3. Check Job Status
Retrieves live processing lifecycle information. Status flags include: pending, running, completed, or failed.
* **Protocol**: `GET`
* **Endpoint**: `http://localhost:8081/extractions/{job_id}`

**Example Request**:
```cmd
curl.exe http://localhost:8081/extractions/4d074e47-9263-4175-8757-b081fed1ccd0
```
**Example Response (200 OK)**:
```json
{
  "job_id": "4d074e47-9263-4175-8757-b081fed1ccd0",
  "status": "completed",
  "submitted_at": "2026-06-04T10:10:59+00:00",
  "completed_at": "2026-06-04T10:11:00+00:00",
  "error": null,
  "matches": 3
}
```

### 4. Fetch Extraction Results
Retrieves detailed file match entries for completed extraction runs. Offers URL query parameters to step through pagination indices.
* **Protocol**: `GET`
* **Endpoint**: `http://localhost:8081/extractions/{job_id}/results`
* **Query Parameters**:
  * `limit` (default: 10) - Maximum records to return.
  * `offset` (default: 0) - Number of records to skip.

**Example Request**:
```cmd
curl.exe "http://localhost:8081/extractions/4d074e47-9263-4175-8757-b081fed1ccd0/results?limit=10&offset=0"
```
**Example Response (200 OK)**:
```json
{
  "job_id": "4d074e47-9263-4175-8757-b081fed1ccd0",
  "limit": 10,
  "offset": 0,
  "results": [
    {
      "file_name": "config.json",
      "full_path": "outer.zip/inner.tar/data/config.json",
      "nesting_depth": 2,
      "size": 1024,
      "source_archive_name": "sample_nested.zip",
      "extracted_at": "2026-06-04T10:11:00+00:00"
    }
  ]
}
```

---

## Testing and Verification

### 1. Setup Environment
Before running any tests, prepare your virtual environment, initialize your environment variables configuration, and install the required dependencies:
```cmd
copy .env.example .env
python -m venv venv
venv\Scripts\pip install -r requirements.txt
```

### 2. Running Tests
You can execute the test suite using a single command:
```cmd
venv\Scripts\pytest
```

The test runner dynamically detects the state of your infrastructure:
* **Unit Tests Only (Offline)**: If the Docker Compose stack is not running, the integration tests will be skipped automatically, and only unit tests (which run in memory with mocked DB sessions) will run.
* **Full Test Suite (Including Integration)**: To run both unit and live database/API integration tests, spin up the Docker stack first:
  1. Start the stack:
     ```cmd
     docker-compose up -d
     ```
  2. Run the tests:
     ```cmd
     venv\Scripts\pytest
     ```

---

## Core Concepts Used

* **Asynchronous Task Queue (ThreadPoolExecutor)**: Offloads the intensive extraction job to run in a background worker thread, allowing the HTTP server to respond with a `202 Accepted` status immediately.
* **Bounded Concurrency**: Manages background worker threads using a restricted concurrency limit (`CONCURRENCY`) to prevent CPU/memory resource exhaustion under heavy request volumes.
* **Stream-Based Processing**: Reads archive indexes and entries using block buffers rather than loading whole files into memory, keeping memory usage constant and lightweight.
* **Thread-Safe Database Writes (SQLAlchemy dbSession)**: Utilizes thread-local scoped database sessions to handle simultaneous operations in multiple threads without connection sharing or transaction race conditions.
* **Recursive Extraction & Zip Bomb Protection**: Recursively scans nested zip/tar archives up to a strict depth limit (`MAX_NESTING_DEPTH`) and skips individual files larger than 512MB to protect the server filesystem from zip bomb attacks.
* **Server-Side Request Forgery (SSRF) Protection**: Resolves remote archive URLs and blocks private/loopback/link-local IP addresses to prevent the service from downloading malicious payloads from the internal network.
* **Graceful Shutdown (Signal Handling)**: Traps shutdown signals (`SIGTERM`, `SIGINT`) to allow running worker threads to finish processing and disposes of connection pools before exiting.
* **Global HTTP Exception Handlers**: Intercepts unhandled errors and default HTTP exceptions globally, returning structured JSON error payloads (`{"error": "<msg>"}`) to protect sensitive traceback leaks.
* **Directory Traversal Protection (isSafeArchivePath)**: Validates archive entry path paths to skip traversal attempts (e.g. `..`), ensuring extraction writes stay within virtual directory boundaries.
* **Structured Naming & Style Compliance (camelCase)**: Implements consistent camelCase naming conventions across functions, methods, helper functions, and the unit test suite to satisfy strict style guide constraints.
* **Structured Logging**: Formats all application logs with execution identifiers, allowing developers to easily trace the lifecycle of a specific background job across multiple threads.
* **Closure-Free Code Architecture**: Declares exception and signal handlers as module-level functions instead of inline nested functions or closures to optimize memory overhead, ease garbage collection, and facilitate component unit testing.






