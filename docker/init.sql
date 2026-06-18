-- Schema for Archive File Extractor Service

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
