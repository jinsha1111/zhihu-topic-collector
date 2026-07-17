from __future__ import annotations

import os
from pathlib import Path
from typing import List

from .models import AppConfig, ProfileConfig


def run_preflight_checks(app_cfg: AppConfig, profile: ProfileConfig) -> List[str]:
    errors: List[str] = []

    root_dir = app_cfg.workspace.root_dir
    if not root_dir.exists():
        errors.append(f"workspace.root_dir 不存在: {root_dir}")
    elif not root_dir.is_dir():
        errors.append(f"workspace.root_dir 不是目录: {root_dir}")

    bundle_root = app_cfg.workspace.bundle_root
    if not bundle_root.exists():
        errors.append(f"workspace.bundle_root 不存在: {bundle_root}")
    elif not bundle_root.is_dir():
        errors.append(f"workspace.bundle_root 不是目录: {bundle_root}")

    script = app_cfg.workspace.entry_scripts.full_run
    if not script.exists():
        errors.append(f"入口脚本不存在: {script}")
    elif not script.is_file():
        errors.append(f"入口脚本不是文件: {script}")
    elif not os.access(script, os.X_OK):
        errors.append(f"入口脚本不可执行: {script}")

    if profile.pipeline.preset == "single_account" and len(profile.account_ids) != 1:
        errors.append("single_account 模式必须提供且仅提供 1 个 account_id")

    if profile.pipeline.preset == "keyword_threshold":
        if len(profile.account_ids) > 1:
            errors.append("keyword_threshold 模式最多 1 个 account_id（可为空表示跑全部）")
        if not profile.pipeline.keyword_target.keywords:
            errors.append("keyword_threshold 模式至少需要 1 个关键词")

    if profile.pipeline.preset == "question_answer":
        if len(profile.account_ids) > 1:
            errors.append("question_answer 模式最多 1 个 account_id（可为空表示跑全部）")
        if not profile.pipeline.keyword_target.keywords:
            errors.append("question_answer 模式至少需要 1 个关键词")

    state_root = app_cfg.workspace.state_root
    try:
        state_root.mkdir(parents=True, exist_ok=True)
        (state_root / "logs").mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        errors.append(f"创建 state_root 失败: {state_root}: {exc}")

    runtime_root = app_cfg.workspace.runtime_root
    try:
        runtime_root.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        errors.append(f"创建 runtime_root 失败: {runtime_root}: {exc}")

    return errors


def ensure_parent(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
