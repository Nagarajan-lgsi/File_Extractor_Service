from app import createApp
from app.config import PORT

application = createApp()

if __name__ == "__main__":
    application.run(host="0.0.0.0", port=PORT)


