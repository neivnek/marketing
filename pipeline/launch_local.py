"""Launch with the workspace Python when the original venv interpreter is missing."""
import os
import runpy
import sys
from pathlib import Path

root = Path(__file__).resolve().parent
sys.path[:0] = [
    str(root),
    str(root.parent / ".tools/python310/Lib/site-packages"),
    str(root / ".venv/Lib/site-packages"),
    str(root.parent / ".venv/Lib/site-packages"),
]
os.chdir(root)
runpy.run_path(str(root / "app2.py"), run_name="__main__")
