from __future__ import annotations

from pathlib import Path


def _read_version() -> str:
    version_file = Path(__file__).resolve().parent / "VERSION"
    try:
        version = version_file.read_text(encoding="utf-8").strip()
    except Exception:
        return "0.0.0"
    return version or "0.0.0"


APP_VERSION = _read_version()
