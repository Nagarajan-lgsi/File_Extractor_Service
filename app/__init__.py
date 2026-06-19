import logging
import signal
import sys
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus

from flask import Flask, jsonify
from werkzeug.exceptions import HTTPException

from app.config import CONCURRENCY, DATABASE_URL, MAX_UPLOAD_BYTES
from app.database import db, getEngine
from app.routes import bp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger(__name__)

# Global reference to flask_app for signal handler to avoid inline function closures
_flask_app_for_shutdown: Flask | None = None


def handleShutdown(signum, frame):  # noqa: ARG001
    global _flask_app_for_shutdown
    if _flask_app_for_shutdown is None:
        return
    log.info("Shutdown signal received — draining in-flight jobs …")
    _flask_app_for_shutdown.executor.shutdown(wait=True)

    with _flask_app_for_shutdown.app_context():
        db.session.remove()
        engine = getEngine()
        if engine is not None:
            engine.dispose()
    sys.exit(0)


def handleHttpException(e):
    return jsonify({"error": e.description}), e.code


def handleException(e):
    if isinstance(e, HTTPException):
        return jsonify({"error": e.description}), e.code
    log.exception("Unhandled server exception")
    return jsonify({"error": "Internal Server Error"}), HTTPStatus.INTERNAL_SERVER_ERROR


def createApp() -> Flask:
    global _flask_app_for_shutdown
    flask_app = Flask(__name__)

    flask_app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES

    flask_app.config["SQLALCHEMY_DATABASE_URI"] = DATABASE_URL
    flask_app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
        "pool_size": CONCURRENCY + 2,
        "max_overflow": 3,
        "pool_pre_ping": True,
        "pool_recycle": 3600,
        "pool_timeout": 30,
    }
    db.init_app(flask_app)

    flask_app.executor = ThreadPoolExecutor(max_workers=CONCURRENCY)

    flask_app.register_blueprint(bp)

    # Register error handlers
    flask_app.register_error_handler(HTTPException, handleHttpException)
    flask_app.register_error_handler(Exception, handleException)

    # Register shutdown signals
    _flask_app_for_shutdown = flask_app
    signal.signal(signal.SIGTERM, handleShutdown)
    signal.signal(signal.SIGINT, handleShutdown)

    log.info("App created (CONCURRENCY=%d)", CONCURRENCY)
    return flask_app

