"""Launch the money tracker whose routes live in the open workspace file."""

# ============================================================================
# Local development launcher
# ============================================================================
# app.py keeps the familiar "python app.py" command while sharing the route
# implementation in import sqlite3.py.
from pathlib import Path
import runpy


if __name__ == "__main__":
    source_file = Path(__file__).parent.parent / "import sqlite3.py"
    runpy.run_path(str(source_file), run_name="__main__")
