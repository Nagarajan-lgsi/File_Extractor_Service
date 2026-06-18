import logging
from contextlib import contextmanager

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy.orm import DeclarativeBase

log = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


db = SQLAlchemy(model_class=Base)


def getEngine():
    try:
        return db.engine
    except RuntimeError:
        return None


@contextmanager
def dbSession():
    try:
        yield db.session
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise


