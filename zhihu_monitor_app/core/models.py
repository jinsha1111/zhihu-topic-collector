from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List


@dataclass(frozen=True)
class WorkspaceEntryScripts:
    full_run: Path


@dataclass(frozen=True)
class WorkspaceConfig:
    root_dir: Path
    bundle_root: Path
    runtime_root: Path
    state_root: Path
    entry_scripts: WorkspaceEntryScripts


@dataclass(frozen=True)
class KeywordTargetConfig:
    keywords: List[str] = field(default_factory=list)
    min_like_count: int = 0
    min_comment_count: int = 0
    min_collect_count: int = 0
    min_share_count: int = 0
    min_answers_per_question: int = 2


@dataclass(frozen=True)
class PipelineConfig:
    preset: str
    source_platform: str
    enable_comment_collection: bool
    enable_transcript: bool
    enable_writer_dataset: bool
    keyword_target: KeywordTargetConfig = field(default_factory=KeywordTargetConfig)


@dataclass(frozen=True)
class ExecutionConfig:
    allow_parallel_runs: bool
    stop_timeout_sec: int
    lookback_days: int
    max_notes_per_keyword: int = 20
    env_overrides: Dict[str, str] = field(default_factory=dict)
    extra_args: List[str] = field(default_factory=list)
    retry_enabled: bool = False
    max_retries: int = 0
    retry_delay_sec: int = 20


@dataclass(frozen=True)
class ProfileConfig:
    profile_id: str
    name: str
    enabled: bool
    account_ids: List[str]
    pipeline: PipelineConfig
    execution: ExecutionConfig


@dataclass(frozen=True)
class AppConfig:
    schema_version: str
    workspace: WorkspaceConfig
    profiles: List[ProfileConfig]


@dataclass(frozen=True)
class RunRecord:
    run_id: str
    profile_id: str
    profile_name: str
    preset: str
    status: str
    started_at: str
    ended_at: str
    duration_sec: float
    exit_code: int
    command_line: str
    log_path: str
