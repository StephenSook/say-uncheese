import subprocess
from pathlib import Path


def test_offlimits_hook():
    subprocess.run(["bash", Path(__file__).with_suffix(".sh")], check=True)
