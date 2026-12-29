"""Resolve the optional local STTN environment, without recording machine paths."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_config = ROOT / "tools" / "sttn-local.json"
STTN = ROOT / "addons" / "subtitles"
if _config.is_file():
    location = json.loads(_config.read_text(encoding="utf-8-sig")).get("directory")
    if location:
        STTN = (ROOT / location).resolve()
STTN_PYTHON = STTN / "runtime" / "Scripts" / "python.exe"
if not STTN_PYTHON.is_file():
    STTN_PYTHON = STTN / "runtime" / "python.exe"
