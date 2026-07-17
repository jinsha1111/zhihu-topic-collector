from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List

from .models import (
    AppConfig,
    ExecutionConfig,
    KeywordTargetConfig,
    PipelineConfig,
    ProfileConfig,
    WorkspaceConfig,
    WorkspaceEntryScripts,
)


class ConfigError(RuntimeError):
    pass


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = REPO_ROOT / "examples" / "app_config.example.json"
LEGACY_DEFAULT_CONFIG_PATH = DEFAULT_CONFIG_PATH


def _read_json(path: Path) -> Dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigError(f"配置文件不存在: {path}") from exc
    except Exception as exc:
        raise ConfigError(f"配置文件 JSON 无效: {path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigError("配置文件顶层必须是 JSON object")
    return payload


def _require_str(data: Dict[str, Any], key: str, prefix: str = "") -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        field = f"{prefix}.{key}" if prefix else key
        raise ConfigError(f"字段 `{field}` 必须是非空字符串")
    return value.strip()


def _require_bool(data: Dict[str, Any], key: str, prefix: str = "") -> bool:
    value = data.get(key)
    if not isinstance(value, bool):
        field = f"{prefix}.{key}" if prefix else key
        raise ConfigError(f"字段 `{field}` 必须是布尔值")
    return value


def _coerce_int(
    data: Dict[str, Any],
    key: str,
    default: int,
    min_value: int,
    max_value: int,
    prefix: str,
) -> int:
    raw = data.get(key, default)
    if raw is None:
        return default
    if not isinstance(raw, int):
        raise ConfigError(f"字段 `{prefix}.{key}` 必须是整数")
    if raw < min_value or raw > max_value:
        raise ConfigError(f"字段 `{prefix}.{key}` 必须在 [{min_value}, {max_value}] 范围内")
    return raw


def _coerce_bool(data: Dict[str, Any], key: str, default: bool, prefix: str) -> bool:
    raw = data.get(key, default)
    if raw is None:
        return default
    if not isinstance(raw, bool):
        raise ConfigError(f"字段 `{prefix}.{key}` 必须是布尔值")
    return raw


def _coerce_env_overrides(raw_execution: Dict[str, Any], prefix: str) -> Dict[str, str]:
    raw = raw_execution.get("env_overrides", {})
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ConfigError(f"字段 `{prefix}.env_overrides` 必须是对象")
    out: Dict[str, str] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key:
            continue
        out[key] = str(v)
    return out


def _coerce_extra_args(raw_execution: Dict[str, Any], prefix: str) -> List[str]:
    raw = raw_execution.get("extra_args", [])
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ConfigError(f"字段 `{prefix}.extra_args` 必须是数组")
    out: List[str] = []
    for item in raw:
        value = str(item).strip()
        if value:
            out.append(value)
    return out


def _coerce_keyword_target(raw_pipeline: Dict[str, Any], prefix: str) -> KeywordTargetConfig:
    raw = raw_pipeline.get("keyword_target", {})
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError(f"字段 `{prefix}.keyword_target` 必须是对象")

    raw_keywords = raw.get("keywords", [])
    if raw_keywords is None:
        raw_keywords = []
    if not isinstance(raw_keywords, list):
        raise ConfigError(f"字段 `{prefix}.keyword_target.keywords` 必须是数组")

    keywords: List[str] = []
    seen: set[str] = set()
    for item in raw_keywords:
        word = str(item).strip()
        if not word:
            continue
        lowered = word.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        keywords.append(word)

    def _threshold(key: str) -> int:
        raw_value = raw.get(key, 0)
        if raw_value is None:
            return 0
        if not isinstance(raw_value, int):
            raise ConfigError(f"字段 `{prefix}.keyword_target.{key}` 必须是整数")
        if raw_value < 0 or raw_value > 1_000_000_000:
            raise ConfigError(f"字段 `{prefix}.keyword_target.{key}` 必须在 [0, 1000000000] 范围内")
        return raw_value

    raw_min_answers = raw.get("min_answers_per_question", 2)
    if raw_min_answers is None:
        raw_min_answers = 2
    if not isinstance(raw_min_answers, int):
        raise ConfigError(f"字段 `{prefix}.keyword_target.min_answers_per_question` 必须是整数")
    if raw_min_answers < 1 or raw_min_answers > 100:
        raise ConfigError(f"字段 `{prefix}.keyword_target.min_answers_per_question` 必须在 [1, 100] 范围内")

    return KeywordTargetConfig(
        keywords=keywords,
        min_like_count=_threshold("min_like_count"),
        min_comment_count=_threshold("min_comment_count"),
        min_collect_count=_threshold("min_collect_count"),
        min_share_count=_threshold("min_share_count"),
        min_answers_per_question=raw_min_answers,
    )


def _parse_workspace(raw: Any) -> WorkspaceConfig:
    if not isinstance(raw, dict):
        raise ConfigError("字段 `workspace` 必须是对象")
    entry_raw = raw.get("entry_scripts")
    if not isinstance(entry_raw, dict):
        raise ConfigError("字段 `workspace.entry_scripts` 必须是对象")

    entry_scripts = WorkspaceEntryScripts(
        full_run=Path(_require_str(entry_raw, "full_run", prefix="workspace.entry_scripts")),
    )

    return WorkspaceConfig(
        root_dir=Path(_require_str(raw, "root_dir", prefix="workspace")),
        bundle_root=Path(_require_str(raw, "bundle_root", prefix="workspace")),
        runtime_root=Path(_require_str(raw, "runtime_root", prefix="workspace")),
        state_root=Path(_require_str(raw, "state_root", prefix="workspace")),
        entry_scripts=entry_scripts,
    )


def _resolve_workspace_paths(workspace: WorkspaceConfig, base_dir: Path) -> WorkspaceConfig:
    def resolve(path: Path) -> Path:
        path = path.expanduser()
        return path if path.is_absolute() else (base_dir / path).resolve()

    return WorkspaceConfig(
        root_dir=resolve(workspace.root_dir),
        bundle_root=resolve(workspace.bundle_root),
        runtime_root=resolve(workspace.runtime_root),
        state_root=resolve(workspace.state_root),
        entry_scripts=WorkspaceEntryScripts(
            full_run=resolve(workspace.entry_scripts.full_run),
        ),
    )


def _parse_profiles(raw: Any) -> List[ProfileConfig]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("字段 `profiles` 必须是非空数组")

    profiles: List[ProfileConfig] = []
    seen_ids: set[str] = set()

    for idx, item in enumerate(raw):
        prefix = f"profiles[{idx}]"
        if not isinstance(item, dict):
            raise ConfigError(f"字段 `{prefix}` 必须是对象")

        profile_id = _require_str(item, "profile_id", prefix=prefix)
        if profile_id in seen_ids:
            raise ConfigError(f"重复的 profile_id: {profile_id}")
        seen_ids.add(profile_id)

        account_ids_raw = item.get("account_ids", [])
        if not isinstance(account_ids_raw, list):
            raise ConfigError(f"字段 `{prefix}.account_ids` 必须是数组")
        account_ids = [str(x).strip() for x in account_ids_raw if str(x).strip()]

        pipeline_raw = item.get("pipeline")
        if not isinstance(pipeline_raw, dict):
            raise ConfigError(f"字段 `{prefix}.pipeline` 必须是对象")

        preset = _require_str(pipeline_raw, "preset", prefix=f"{prefix}.pipeline")
        allowed_presets = {"single_account", "keyword_threshold", "question_answer"}
        if preset not in allowed_presets:
            raise ConfigError(f"字段 `{prefix}.pipeline.preset` 无效: {preset}")

        source_platform = _require_str(pipeline_raw, "source_platform", prefix=f"{prefix}.pipeline")
        if source_platform != "zhihu":
            raise ConfigError(f"字段 `{prefix}.pipeline.source_platform` 必须为 zhihu")

        keyword_target = _coerce_keyword_target(pipeline_raw, f"{prefix}.pipeline")
        if preset == "single_account" and len(account_ids) != 1:
            raise ConfigError(f"字段 `{prefix}.account_ids` 在 single_account 模式下必须且仅能有 1 项")
        if preset == "keyword_threshold":
            if len(account_ids) > 1:
                raise ConfigError(f"字段 `{prefix}.account_ids` 在 keyword_threshold 模式下最多 1 项")
            if not keyword_target.keywords:
                raise ConfigError(f"字段 `{prefix}.pipeline.keyword_target.keywords` 在 keyword_threshold 模式下不能为空")
        if preset == "question_answer":
            if len(account_ids) > 1:
                raise ConfigError(f"字段 `{prefix}.account_ids` 在 question_answer 模式下最多 1 项")
            if not keyword_target.keywords:
                raise ConfigError(f"字段 `{prefix}.pipeline.keyword_target.keywords` 在 question_answer 模式下不能为空")

        pipeline = PipelineConfig(
            preset=preset,
            source_platform=source_platform,
            enable_comment_collection=_require_bool(
                pipeline_raw,
                "enable_comment_collection",
                prefix=f"{prefix}.pipeline",
            ),
            enable_transcript=_require_bool(pipeline_raw, "enable_transcript", prefix=f"{prefix}.pipeline"),
            enable_writer_dataset=_require_bool(
                pipeline_raw,
                "enable_writer_dataset",
                prefix=f"{prefix}.pipeline",
            ),
            keyword_target=keyword_target,
        )

        execution_raw = item.get("execution")
        if not isinstance(execution_raw, dict):
            raise ConfigError(f"字段 `{prefix}.execution` 必须是对象")

        execution = ExecutionConfig(
            allow_parallel_runs=_require_bool(
                execution_raw,
                "allow_parallel_runs",
                prefix=f"{prefix}.execution",
            ),
            stop_timeout_sec=_coerce_int(
                execution_raw,
                "stop_timeout_sec",
                default=30,
                min_value=5,
                max_value=600,
                prefix=f"{prefix}.execution",
            ),
            lookback_days=_coerce_int(
                execution_raw,
                "lookback_days",
                default=7,
                min_value=1,
                max_value=3650,
                prefix=f"{prefix}.execution",
            ),
            max_notes_per_keyword=_coerce_int(
                execution_raw,
                "max_notes_per_keyword",
                default=20,
                min_value=20,
                max_value=10000,
                prefix=f"{prefix}.execution",
            ),
            env_overrides=_coerce_env_overrides(execution_raw, prefix=f"{prefix}.execution"),
            extra_args=_coerce_extra_args(execution_raw, prefix=f"{prefix}.execution"),
            retry_enabled=_coerce_bool(
                execution_raw,
                "retry_enabled",
                default=False,
                prefix=f"{prefix}.execution",
            ),
            max_retries=_coerce_int(
                execution_raw,
                "max_retries",
                default=0,
                min_value=0,
                max_value=10,
                prefix=f"{prefix}.execution",
            ),
            retry_delay_sec=_coerce_int(
                execution_raw,
                "retry_delay_sec",
                default=20,
                min_value=1,
                max_value=3600,
                prefix=f"{prefix}.execution",
            ),
        )

        profiles.append(
            ProfileConfig(
                profile_id=profile_id,
                name=_require_str(item, "name", prefix=prefix),
                enabled=_require_bool(item, "enabled", prefix=prefix),
                account_ids=account_ids,
                pipeline=pipeline,
                execution=execution,
            )
        )

    return profiles


def load_app_config(config_path: Path) -> AppConfig:
    config_path = config_path.expanduser().resolve()
    raw = _read_json(config_path)
    schema_version = _require_str(raw, "schema_version")
    if schema_version != "1.0.0":
        raise ConfigError(f"不支持的 schema_version: {schema_version}，期望 1.0.0")
    base_dir = config_path.parent.parent if config_path.parent.name == "examples" else config_path.parent
    workspace = _resolve_workspace_paths(_parse_workspace(raw.get("workspace")), base_dir)
    profiles = _parse_profiles(raw.get("profiles"))
    return AppConfig(schema_version=schema_version, workspace=workspace, profiles=profiles)


def resolve_config_path(maybe_path: str | None) -> Path:
    if maybe_path:
        return Path(maybe_path).expanduser().resolve()
    if DEFAULT_CONFIG_PATH.exists():
        return DEFAULT_CONFIG_PATH
    if LEGACY_DEFAULT_CONFIG_PATH.exists():
        return LEGACY_DEFAULT_CONFIG_PATH
    return DEFAULT_CONFIG_PATH


def app_config_to_dict(cfg: AppConfig) -> Dict[str, Any]:
    data = asdict(cfg)
    workspace = data.get("workspace", {})
    if isinstance(workspace, dict):
        for key in ["root_dir", "bundle_root", "runtime_root", "state_root"]:
            if key in workspace:
                workspace[key] = str(workspace[key])
        entry_scripts = workspace.get("entry_scripts")
        if isinstance(entry_scripts, dict) and "full_run" in entry_scripts:
            entry_scripts["full_run"] = str(entry_scripts["full_run"])
    return data


def save_app_config(cfg: AppConfig, path: Path) -> None:
    payload = app_config_to_dict(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
