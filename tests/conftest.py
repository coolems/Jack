"""Pytest bootstrap for the SERVER tests: make SERVER the import root + cwd."""

import os
import sys

_SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _SERVER_DIR not in sys.path:
    sys.path.insert(0, _SERVER_DIR)
os.chdir(_SERVER_DIR)
