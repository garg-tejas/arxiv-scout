"""The Dockerfile's pinned uv must satisfy the version pyproject.toml requires."""

import re
import tomllib
import unittest
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]


def version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


class DockerfileTests(unittest.TestCase):
    def setUp(self):
        self.dockerfile = (BACKEND / "Dockerfile").read_text()

    def test_image_uv_satisfies_required_version(self):
        config = tomllib.loads((BACKEND / "pyproject.toml").read_text())
        required = config["tool"]["uv"]["required-version"]
        self.assertTrue(required.startswith(">="), required)
        pinned = re.search(r"astral-sh/uv:([\d.]+)", self.dockerfile)
        self.assertIsNotNone(pinned, "the image must pin a uv version")
        self.assertGreaterEqual(
            version(pinned.group(1)), version(required.removeprefix(">="))
        )

    def test_every_backend_package_is_copied_into_the_image(self):
        config = tomllib.loads((BACKEND / "pyproject.toml").read_text())
        packages = config["tool"]["hatch"]["build"]["targets"]["wheel"]["packages"]
        for package in packages:
            self.assertIn(f"COPY {package} ./{package}", self.dockerfile)


if __name__ == "__main__":
    unittest.main()
