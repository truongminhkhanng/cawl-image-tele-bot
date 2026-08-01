"""Container healthcheck without contacting Telegram."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

import app
import app.main


def main() -> None:
    _ = (app.__version__, app.main.run)  # Import application and runtime dependencies.
    data_dir = Path(os.getenv("DATA_DIR", "/data")).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".health-", dir=data_dir)
    os.close(fd)
    Path(temporary).unlink(missing_ok=True)
    subprocess.run(
        [os.getenv("GALLERY_DL_BINARY", "gallery-dl"), "--version"],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=10,
    )


if __name__ == "__main__":
    main()
