from services.background.server import BackgroundApp
from services.picture.cli import main

if __name__ == "__main__":
    main(BackgroundApp, 8092)
