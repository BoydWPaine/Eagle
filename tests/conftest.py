"""Pytest path setup for Eagle.

Puts the repository root on sys.path so `import eagle` works as soon as the
backend lane adds the package, including before a reinstall.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROOT_STR = str(ROOT)
if ROOT_STR not in sys.path:
    sys.path.insert(0, ROOT_STR)
