import sys
from pathlib import Path

# Ensure the SDK package is importable from tests (sdk/python/)
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
