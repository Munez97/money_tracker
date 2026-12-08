# ============================================================================
# Production WSGI entry point
# ============================================================================
# Load the shared Flask application and initialize the SQLite schema once.
from pathlib import Path
import runpy


project_root = Path(__file__).resolve().parent.parent
application_source = project_root / "import sqlite3.py"
application_context = runpy.run_path(
    str(application_source),
    run_name="money_tracker_wsgi",
)

app = application_context["app"]
application_context["init_db"]()
application = app
