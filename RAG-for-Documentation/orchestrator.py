"""Run ingestion, sync its changes, and reindex RAG only when needed."""
from __future__ import annotations

import os
import subprocess
import sys

import config


def run_ingestion() -> None:
    ingest_dir = config.BASE_DIR.parent / "unstructured-ingest"
    script = ingest_dir / "examples" / "google_drive.py"
    if os.name == "nt":
        default_python = ingest_dir / ".venv" / "Scripts" / "python.exe"
    else:
        default_python = ingest_dir / ".venv" / "bin" / "python"

    python = os.getenv("UNSTRUCTURED_INGEST_PYTHON")
    if not python:
        python = str(default_python) if default_python.is_file() else sys.executable

    environment = os.environ.copy()
    environment["RAG_DATA_PATH"] = str(config.DATA_PATH)
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(ingest_dir), environment.get("PYTHONPATH", "")))
    )
    subprocess.run(
        [python, str(script)],
        cwd=ingest_dir,
        env=environment,
        check=True,
    )


def run() -> dict:
    import audit
    import ingest
    import sync_changes

    run_ingestion()
    change_stats = sync_changes.run()
    if not ingest.needs_reindex():
        return {"changes": change_stats, "index_stats": None}

    index_stats = ingest.run()
    audit.log("ingest", None, **index_stats)
    return {"changes": change_stats, "index_stats": index_stats}
