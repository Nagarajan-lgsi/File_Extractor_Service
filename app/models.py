from sqlalchemy import (BigInteger, Column, DateTime, ForeignKey, Integer,
                        String, Text)
from sqlalchemy.orm import relationship

from app.config import DB_TABLE, JOBS_TABLE
from app.database import Base


class Job(Base):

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
