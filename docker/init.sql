-- DDL Schema for Archive File Extractor Service
--
-- Run automatically by PostgreSQL container on first start via
-- docker-entrypoint-initdb.d, or manually: psql -U <user> -d <db> -f init.sql
--
-- COMPLIANCE WITH DATABASE STORAGE REQUIREMENTS:
-- 1. `archive_jobs`: Stores job metadata (id, status, submitted_at, completed_at, error, matches).
-- 2. `archive_matches`: Stores metadata for each matching file.
--    - Keeps `job_id` referencing `archive_jobs` with ON DELETE CASCADE to automatically clean up matches when jobs are deleted.
--    - Stores `full_path` (supporting nested chain), `file_name`, `size`, `nesting_depth`, `extracted_at`, and `source_archive_name`.
--    - Indexes `job_id` to optimize query/pagination performance.

CREATE TABLE IF NOT EXISTS archive_jobs (
    id           VARCHAR(36)  PRIMARY KEY,
    status       VARCHAR(20)  NOT NULL,          -- pending | running | completed | failed
    submitted_at TIMESTAMP    NOT NULL,
    completed_at TIMESTAMP,
    error        TEXT,
    matches      INTEGER      NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS archive_matches (
    id                   SERIAL       PRIMARY KEY,
    job_id               VARCHAR(36)  NOT NULL REFERENCES archive_jobs(id) ON DELETE CASCADE,
    full_path            TEXT         NOT NULL,  -- e.g. outer.zip/inner.tar.gz/data/file.json
    file_name            TEXT         NOT NULL,
    size                 BIGINT       NOT NULL,
    nesting_depth        INTEGER      NOT NULL,
    extracted_at         TIMESTAMP    NOT NULL,
    source_archive_name  TEXT         NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_archive_matches_job_id ON archive_matches(job_id);
