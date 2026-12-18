from services.picture.cli import main
from services.picture.server import PictureApp

if __name__ == "__main__":
    main(PictureApp, 8090)
