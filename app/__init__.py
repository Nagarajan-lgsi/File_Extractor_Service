"""Flask application factory."""

import logging
import signal
import sys
from concurrent.futures import ThreadPoolExecutor

from flask import Flask

from app.config import CONCURRENCY, MAX_UPLOAD_BYTES
from app.database import _session_factory, engine
from app.routes import bp

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
log = logging.getLogger(__name__)


def create_app() -> Flask:
    """Create and configure the Flask application.

    Returns:
        A configured Flask instance with the API blueprint registered
        and a bounded ``ThreadPoolExecutor`` attached as ``app.executor``.
    """
    flask_app = Flask(__name__)

    # Enforce a maximum upload size to prevent resource exhaustion.
    flask_app.config["MAX_CONTENT_LENGTH"] = MAX_UPLOAD_BYTES

    # CONCURRENCY & BOUNDED RESOURCE USAGE:
    # A bounded thread pool runs extraction jobs concurrently. 
    # The pool size (max_workers) is restricted to CONCURRENCY (based on CPU count + 4)
    # to prevent CPU exhaustion and thread starvation under heavy concurrent load.
    flask_app.executor = ThreadPoolExecutor(max_workers=CONCURRENCY)

    flask_app.register_blueprint(bp)

    _register_shutdown_handler(flask_app)

    log.info("App created (CONCURRENCY=%d)", CONCURRENCY)
    return flask_app


def _register_shutdown_handler(flask_app: Flask) -> None:
    """Register SIGTERM/SIGINT handlers for graceful shutdown."""

    def handle_shutdown(signum, frame):  # noqa: ARG001
        log.info("Shutdown signal received — draining in-flight jobs …")
        flask_app.executor.shutdown(wait=True)

        _session_factory.remove()
        if engine is not None:
            engine.dispose()
        sys.exit(0)

    signal.signal(signal.SIGTERM, handle_shutdown)
    signal.signal(signal.SIGINT, handle_shutdown)
