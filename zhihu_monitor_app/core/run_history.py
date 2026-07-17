from __future__ import annotations

import json
from pathlib import Path
from typing import List

from .models import RunRecord
from .preflight import ensure_parent


MAX_HISTORY = 30


def _record_to_dict(record: RunRecord) -> dict:
    return {
        "run_id": record.run_id,
        "profile_id": record.profile_id,
        "profile_name": record.profile_name,
        "preset": record.preset,
        "status": record.status,
        "started_at": record.started_at,
        "ended_at": record.ended_at,
        "duration_sec": record.duration_sec,
        "exit_code": record.exit_code,
        "command_line": record.command_line,
        "log_path": record.log_path,
    }


def _dict_to_record(data: dict) -> RunRecord:
    return RunRecord(
        run_id=str(data.get("run_id", "")),
        profile_id=str(data.get("profile_id", "")),
        profile_name=str(data.get("profile_name", "")),
        preset=str(data.get("preset", "")),
        status=str(data.get("status", "")),
        started_at=str(data.get("started_at", "")),
        ended_at=str(data.get("ended_at", "")),
        duration_sec=float(data.get("duration_sec", 0.0)),
        exit_code=int(data.get("exit_code", -1)),
        command_line=str(data.get("command_line", "")),
        log_path=str(data.get("log_path", "")),
    )


def load_history(path: Path) -> List[RunRecord]:
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(payload, list):
        return []

    out: List[RunRecord] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        try:
            out.append(_dict_to_record(item))
        except Exception:
            continue
    return out


def append_history(path: Path, record: RunRecord) -> List[RunRecord]:
    history = load_history(path)
    history.insert(0, record)
    history = history[:MAX_HISTORY]
    ensure_parent(path)
    payload = [_record_to_dict(x) for x in history]
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return history
