"""SQLAlchemy engine, declarative base, and session factory."""

import logging
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, scoped_session, sessionmaker

from app.config import CONCURRENCY, DATABASE_URL

log = logging.getLogger(__name__)

engine = None

# CONNECTION POOLING:
# SQLAlchemy's engine is configured with a connection pool to safely manage concurrent
# database access from background threads. pool_size is aligned with the executor thread capacity 
# (CONCURRENCY + 2) so threads do not starve for connections. pool_pre_ping validates connection health 
# before use, and pool_timeout raises if no connection becomes available within 30 seconds.
try:
    engine = create_engine(
        DATABASE_URL,
        pool_size=CONCURRENCY + 2,
        max_overflow=3,
        pool_pre_ping=True,  # validate connection health before use
        pool_recycle=3600,  # recycle connections every hour
        pool_timeout=30,  # raise after 30 s if no connection available
    )
    log.info("SQLAlchemy engine ready (pool_size=%d)", CONCURRENCY + 2)
except Exception as exc:
    log.error("SQLAlchemy engine creation failed: %s", exc)


class Base(DeclarativeBase):
    """Shared declarative base for all ORM models."""


_session_factory = scoped_session(sessionmaker(bind=engine, expire_on_commit=False))


@contextmanager
def db_session():
    """Yield a thread-local SQLAlchemy Session.

    RACE CONDITIONS ON SHARED STATE:
    Uses SQLAlchemy's `scoped_session` which ensures that each thread receives its own
    isolated, thread-local Session object. This prevents cross-thread session sharing 
    and session-level race conditions.

    CONNECTION POOLING & SAFE DB WRITES:
    Uses a context manager to handle transactions. Commits on clean exit; rolls back and
    re-raises on exception. The session is closed and discarded in the ``finally`` block.

    Commits on clean exit; rolls back and re-raises on exception.
    ``scoped_session`` ensures each thread receives its own session
    automatically — no explicit locking required.
    """
    session = _session_factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        _session_factory.remove()
