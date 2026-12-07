"""Build the deployable UnderCover Lambda zip."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "build"
PACKAGE = BUILD / "lambda"
ZIP = BUILD / "undercover-lambda.zip"


def run(*arguments: str, cwd: Path = ROOT) -> None:
    """Run a subprocess without invoking a shell."""
    subprocess.run(arguments, cwd=cwd, check=True)  # noqa: S603


def main() -> None:
    """Export server dependencies, copy application files, and zip them."""
    with tempfile.TemporaryDirectory(prefix="undercover-lambda-") as temporary:
        temporary_path = Path(temporary)
        requirements = temporary_path / "requirements.txt"
        run(
            "uv",
            "export",
            "--only-group",
            "server",
            "--no-hashes",
            "--no-emit-project",
            "--output-file",
            str(requirements),
        )
        if not (ROOT / "dashboard" / "dist").is_dir():
            raise SystemExit("dashboard/dist is missing; run npm run build first")
        if PACKAGE.exists():
            shutil.rmtree(PACKAGE)
        PACKAGE.mkdir(parents=True)
        run(
            "uv",
            "pip",
            "install",
            "--target",
            str(PACKAGE),
            "--python-platform",
            "x86_64-manylinux2014",
            "--python-version",
            "3.12",
            "--only-binary",
            ":all:",
            "--requirement",
            str(requirements),
        )
        for name in ("backend", "data"):
            shutil.copytree(
                ROOT / name,
                PACKAGE / name,
                ignore=shutil.ignore_patterns("tests", "__pycache__", "*.pyc"),
            )
        shutil.copytree(ROOT / "dashboard" / "dist", PACKAGE / "dashboard" / "dist")
    if ZIP.exists():
        ZIP.unlink()
    archive = shutil.make_archive(str(ZIP.with_suffix("")), "zip", PACKAGE)
    size = Path(archive).stat().st_size
    print(f"{archive}: {size / 1024 / 1024:.2f} MiB ({size} bytes)")
    if size > 50 * 1024 * 1024:
        raise SystemExit("Lambda deployment package exceeds the 50 MiB zipped limit")


if __name__ == "__main__":
    main()
