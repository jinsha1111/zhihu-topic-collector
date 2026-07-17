from __future__ import annotations

import argparse
import copy
import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Tuple


DEFAULT_EXECUTION_FIELDS: Dict[str, Any] = {
    "max_notes_per_keyword": 20,
    "env_overrides": {},
    "extra_args": [],
    "retry_enabled": False,
    "max_retries": 0,
    "retry_delay_sec": 20,
}


def _load_json(path: Path) -> Dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise RuntimeError("config must be a JSON object")
    return data


def _normalize_execution_fields(execution: Dict[str, Any], notes: List[str], profile_id: str) -> bool:
    changed = False
    for key, default_value in DEFAULT_EXECUTION_FIELDS.items():
        if key not in execution:
            execution[key] = copy.deepcopy(default_value)
            notes.append(f"{profile_id}: add execution.{key}={default_value!r}")
            changed = True
    return changed


def _normalize_config(data: Dict[str, Any]) -> Tuple[Dict[str, Any], bool, List[str]]:
    changed = False
    notes: List[str] = []

    schema_version = data.get("schema_version")
    if schema_version is None:
        data["schema_version"] = "1.0.0"
        notes.append("set schema_version=1.0.0 (missing)")
        changed = True

    profiles = data.get("profiles")
    if not isinstance(profiles, list):
        raise RuntimeError("field `profiles` must be array")

    for idx, profile in enumerate(profiles):
        if not isinstance(profile, dict):
            raise RuntimeError(f"profiles[{idx}] must be object")
        profile_id = str(profile.get("profile_id", f"profiles[{idx}]"))
        execution = profile.get("execution")
        if execution is None:
            execution = {}
            profile["execution"] = execution
            notes.append(f"{profile_id}: add execution={{}}")
            changed = True
        if not isinstance(execution, dict):
            raise RuntimeError(f"{profile_id}: execution must be object")
        if _normalize_execution_fields(execution, notes, profile_id):
            changed = True

    return data, changed, notes


def _backup_config(config_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = backup_dir / f"{config_path.stem}.{stamp}.bak.json"
    backup_path.write_text(config_path.read_text(encoding="utf-8"), encoding="utf-8")
    return backup_path


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="迁移知乎采集器配置到 v1 默认字段集合")
    parser.add_argument("--config", required=True, help="待迁移配置文件路径")
    parser.add_argument(
        "--backup-dir",
        default="",
        help="备份目录（默认：<config_dir>/config_backups）",
    )
    parser.add_argument("--dry-run", action="store_true", help="仅预览迁移，不写回")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    config_path = Path(args.config).expanduser().resolve()
    if not config_path.is_file():
        raise FileNotFoundError(f"config not found: {config_path}")

    backup_dir = (
        Path(args.backup_dir).expanduser().resolve()
        if args.backup_dir
        else config_path.parent / "config_backups"
    )

    raw = _load_json(config_path)
    migrated, changed, notes = _normalize_config(raw)

    if not changed:
        print("[OK] config migration not needed")
        return 0

    print("[INFO] migration changes:")
    for note in notes:
        print(f"  - {note}")

    if args.dry_run:
        print("[OK] dry-run completed, no file written")
        return 0

    backup_path = _backup_config(config_path, backup_dir)
    _write_json(config_path, migrated)
    print(f"[OK] backup created: {backup_path}")
    print(f"[OK] config migrated in place: {config_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
