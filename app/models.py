"""ORM models: Job and ExtractedFile.

COMPLIANCE WITH DATABASE STORAGE REQUIREMENTS:
1. Job model tracks background execution progress:
   - id: Unique UUID for the extraction job
   - status: State of execution (pending, running, completed, failed)
   - submitted_at: Timestamp when the job was submitted
   - completed_at: Timestamp when execution finished (null if pending/running)
   - error: Logs failure root causes (null if success)
   - matches: Running count of total matches discovered
2. ExtractedFile model stores metadata for every matching file:
   - job_id: Foreign Key linking to the extraction job with ON DELETE CASCADE
   - full_path: Virtual file path with nesting chain (e.g. outer.zip/inner.tar/file.json)
   - file_name: Base name of the matching file
   - size: BigInteger representation of the file size in bytes
   - nesting_depth: Depth level of the archive traversal
   - extracted_at: Timestamp when extraction matching occurred
   - source_archive_name: Base name of the root source archive
"""

from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Integer,
                        String, Text)
from sqlalchemy.orm import relationship

from app.config import DB_TABLE, JOBS_TABLE
from app.database import Base


class Job(Base):
    """Represents a single extraction job submitted by a client."""

    __tablename__ = JOBS_TABLE

    id = Column(String(36), primary_key=True)
    status = Column(String(20), nullable=False)
    submitted_at = Column(DateTime(timezone=True), nullable=False)
    completed_at = Column(DateTime(timezone=True), nullable=True)
    error = Column(Text, nullable=True)
    matches = Column(Integer, nullable=False, default=0)

    files = relationship(
        "ExtractedFile",
        back_populates="job",
        cascade="all, delete-orphan",
        passive_deletes=True,
        lazy="select",
    )


class ExtractedFile(Base):
    """Represents a single file matched within an extraction job."""

    __tablename__ = DB_TABLE

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(
        String(36),
        ForeignKey(f"{JOBS_TABLE}.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    full_path = Column(Text, nullable=False)
    file_name = Column(Text, nullable=False)
    size = Column(BigInteger, nullable=False)
    nesting_depth = Column(Integer, nullable=False)
    extracted_at = Column(DateTime(timezone=True), nullable=False)
    source_archive_name = Column(Text, nullable=False)

    job = relationship("Job", back_populates="files")
