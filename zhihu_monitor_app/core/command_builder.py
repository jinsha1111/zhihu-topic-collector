from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List

from .models import AppConfig, ProfileConfig


@dataclass(frozen=True)
class BuiltCommand:
    argv: List[str]
    env: Dict[str, str]
    preset: str


class CommandBuildError(RuntimeError):
    pass


def _build_common_collect_lookback_args(lookback_days: int) -> List[str]:
    # 统一收敛到同一 lookback，避免链路时间窗不一致。
    return [
        "--lookback-days",
        str(lookback_days),
        "--dy-transcript-lookback-days",
        str(lookback_days),
        "--dy-browser-comments-lookback-days",
        str(lookback_days),
        "--dy-writer-lookback-days",
        str(lookback_days),
    ]


def build_command(app_cfg: AppConfig, profile: ProfileConfig) -> BuiltCommand:
    script = str(app_cfg.workspace.entry_scripts.full_run)
    preset = profile.pipeline.preset
    lookback_days = int(profile.execution.lookback_days)

    env: Dict[str, str] = dict(profile.execution.env_overrides)
    env.setdefault("ZHIHU_PIPELINE_PRESET", preset)
    env.setdefault("ZHIHU_SOURCE_PLATFORM", profile.pipeline.source_platform)
    env.setdefault("ZHIHU_PROFILE_ID", profile.profile_id)
    env.setdefault("ZHIHU_PROFILE_NAME", profile.name)
    env.setdefault("ZHIHU_ENABLE_COMMENT_COLLECTION", "1" if profile.pipeline.enable_comment_collection else "0")
    env.setdefault("TOPIC_CRAWLER_MAX_NOTES_COUNT", str(int(profile.execution.max_notes_per_keyword)))

    kw_target = profile.pipeline.keyword_target
    env.setdefault("ZHIHU_KEYWORD_TARGET_MIN_LIKE", str(int(kw_target.min_like_count)))
    env.setdefault("ZHIHU_KEYWORD_TARGET_MIN_COMMENT", str(int(kw_target.min_comment_count)))
    env.setdefault("ZHIHU_KEYWORD_TARGET_MIN_COLLECT", str(int(kw_target.min_collect_count)))
    env.setdefault("ZHIHU_KEYWORD_TARGET_MIN_SHARE", str(int(kw_target.min_share_count)))
    env.setdefault("ZHIHU_QA_MIN_ANSWERS", str(int(kw_target.min_answers_per_question)))
    # 透传给 MediaCrawler 的知乎热度过滤（主流程前置过滤）
    env.setdefault("TOPIC_ZHIHU_MIN_VOTEUP", str(int(kw_target.min_like_count)))
    env.setdefault("TOPIC_ZHIHU_MIN_COMMENT", str(int(kw_target.min_comment_count)))

    lookback_args = _build_common_collect_lookback_args(lookback_days)

    argv: List[str]
    if preset == "single_account":
        if len(profile.account_ids) != 1:
            raise CommandBuildError("single_account 模式需要且仅支持 1 个 account_id")
        argv = [script, "--account-id", profile.account_ids[0]] + lookback_args
    elif preset == "keyword_threshold":
        if len(profile.account_ids) > 1:
            raise CommandBuildError("keyword_threshold 模式最多支持 1 个 account_id")
        argv = [script, "--skip-creator-tracking"] + lookback_args
        if profile.account_ids:
            argv += ["--account-id", profile.account_ids[0]]

        keywords = profile.pipeline.keyword_target.keywords
        if keywords:
            keyword_csv = ",".join(keywords)
            argv += ["--keyword-override-csv", keyword_csv]
            env.setdefault("ZHIHU_KEYWORD_TARGET_KEYWORDS", keyword_csv)
            env.setdefault("ZHIHU_CRAWL_KEYWORDS_OVERRIDE", keyword_csv)
            env.setdefault("ZHIHU_CRAWL_MAX_KEYWORDS", str(max(1, len(keywords))))
    elif preset == "question_answer":
        if len(profile.account_ids) > 1:
            raise CommandBuildError("question_answer 模式最多支持 1 个 account_id")
        argv = [script, "--skip-creator-tracking"] + lookback_args
        if profile.account_ids:
            argv += ["--account-id", profile.account_ids[0]]

        keywords = profile.pipeline.keyword_target.keywords
        if keywords:
            keyword_csv = ",".join(keywords)
            argv += ["--keyword-override-csv", keyword_csv]
            env.setdefault("ZHIHU_KEYWORD_TARGET_KEYWORDS", keyword_csv)
            env.setdefault("ZHIHU_CRAWL_KEYWORDS_OVERRIDE", keyword_csv)
            env.setdefault("ZHIHU_CRAWL_MAX_KEYWORDS", str(max(1, len(keywords))))
    else:
        raise CommandBuildError(f"知乎应用仅支持 single_account / keyword_threshold / question_answer，当前为: {preset}")

    if profile.execution.extra_args:
        argv.extend(profile.execution.extra_args)

    return BuiltCommand(argv=argv, env=env, preset=preset)
