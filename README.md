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
Before running the container, you must run the [init.sql](file:///d:/PSA_Task/lgsi-interview/docker/init.sql) script against your database to set up the necessary tables.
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
Before running any tests, prepare your virtual environment and install the required dependencies:
```cmd
python -m venv venv
venv\Scripts\pip install -r requirements.txt
```

### 2. Running Unit Tests
Unit tests use mocked database sessions and do not require Docker or an active database instance.
```cmd
venv\Scripts\pytest
```

### 3. Running Integration Tests
Integration tests run against a live API and database instance.

1. **Spin up the Docker Compose stack** (this starts the app on port `8081` and PostgreSQL on port `5433`):
   ```cmd
   docker-compose up -d
   ```
2. **Execute the tests**:
   When the Docker containers are active and healthy, running `pytest` will automatically trigger the integration tests:
   ```cmd
   venv\Scripts\pytest
   ```

---



