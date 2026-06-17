"""Application entry point."""

from app import create_app
from app.config import PORT

application = create_app()

if __name__ == "__main__":
    application.run(host="0.0.0.0", port=PORT)


