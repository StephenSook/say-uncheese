from services.picture.server import PictureApp
from tests.picture.cli import OriginCLI


class TestPictureCLI(OriginCLI):
    app = PictureApp
    port = 8090
    options = ["--delay", "0.25", "--chunk-size", "2"]
