from services.background.server import BackgroundApp
from tests.picture.cli import OriginCLI


class TestBackgroundCLI(OriginCLI):
    app = BackgroundApp
    port = 8092
    options = ["--delay", "0.25", "--chunk-size", "2"]
