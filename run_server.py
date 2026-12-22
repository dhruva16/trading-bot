"""Starts the dashboard with this folder's .venv packages (used by .claude/launch.json)."""
import os
import site
import sys
from pathlib import Path

here = Path(__file__).resolve().parent
os.chdir(here)
sys.path.insert(0, str(here))
for p in (here / ".venv/lib").glob("python*/site-packages"):
    site.addsitedir(str(p))

import uvicorn  # noqa: E402

uvicorn.run("app:app", host="127.0.0.1", port=8000)
