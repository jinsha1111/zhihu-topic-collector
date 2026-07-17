#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="${SCRIPT_DIR}"
TOOLS_ROOT="${SCRIPT_DIR}"

BUNDLE_ROOT="${BUNDLE_ROOT:-${APP_ROOT}/examples/mock_bundle}"
RUNTIME_ROOT="${RUNTIME_ROOT:-${APP_ROOT}/runtime}"
MEDIACRAWLER_ROOT="${MEDIACRAWLER_ROOT:-${APP_ROOT}/examples/mock_mediacrawler}"
ZHIHU_CONFIG_PATH="${ZHIHU_CONFIG_PATH:-${APP_ROOT}/examples/topic_monitor_accounts.example.json}"
ZHIHU_STATE_ROOT="${ZHIHU_STATE_ROOT:-${APP_ROOT}/state}"

BUNDLE_PY="${BUNDLE_ROOT}/.venv/bin/python"
if [[ ! -x "${BUNDLE_PY}" ]]; then
  BUNDLE_PY="$(command -v python3 || true)"
fi
if [[ -z "${BUNDLE_PY}" ]]; then
  echo "python3 not found. please setup runtime first."
  exit 1
fi

RUNNER_PID=""
FILTER_PID=""
IS_PAUSED=0

emit_stage() {
  local stage="$1"
  local status="$2"
  local progress="$3"
  local text="$4"
  echo "[STAGE] ${stage}|${status}|${progress}|${text}"
}

terminate_child_group() {
  local pid="$1"
  if [[ -z "${pid}" ]]; then
    return 0
  fi
  if ! kill -0 "${pid}" 2>/dev/null; then
    return 0
  fi
  kill -CONT "-${pid}" 2>/dev/null || true
  kill -TERM "-${pid}" 2>/dev/null || true
  sleep 1
  kill -KILL "-${pid}" 2>/dev/null || true
}

pause_child_group() {
  local pid="$1"
  if [[ -z "${pid}" ]]; then
    return 0
  fi
  if ! kill -0 "${pid}" 2>/dev/null; then
    return 0
  fi
  kill -STOP "-${pid}" 2>/dev/null || true
}

resume_child_group() {
  local pid="$1"
  if [[ -z "${pid}" ]]; then
    return 0
  fi
  if ! kill -0 "${pid}" 2>/dev/null; then
    return 0
  fi
  kill -CONT "-${pid}" 2>/dev/null || true
}

wait_for_child_exit() {
  local pid="$1"
  local rc=0
  while true; do
    wait -f "${pid}"
    rc=$?
    if [[ "${rc}" -eq 138 || "${rc}" -eq 140 ]]; then
      if kill -0 "${pid}" 2>/dev/null; then
        continue
      fi
    fi
    return "${rc}"
  done
}

on_terminate_signal() {
  echo "[WARN] received terminate signal, stopping child processes ..."
  terminate_child_group "${RUNNER_PID}"
  terminate_child_group "${FILTER_PID}"
  cleanup_stale_zhihu_cdp_browser || true
  exit 143
}

on_pause_signal() {
  if [[ "${IS_PAUSED}" == "1" ]]; then
    return 0
  fi
  IS_PAUSED=1
  echo "[INFO] received pause signal, pausing child processes ..."
  pause_child_group "${RUNNER_PID}"
  pause_child_group "${FILTER_PID}"
}

on_resume_signal() {
  if [[ "${IS_PAUSED}" == "0" ]]; then
    return 0
  fi
  IS_PAUSED=0
  echo "[INFO] received resume signal, resuming child processes ..."
  resume_child_group "${RUNNER_PID}"
  resume_child_group "${FILTER_PID}"
}

cleanup_stale_zhihu_cdp_browser() {
  local cdp_user_data_dir="${MEDIACRAWLER_ROOT}/browser_data/cdp_zhihu_user_data_dir"
  local ps_lines
  local pids=()
  local remain=()
  local pid=""

  if [[ ! -d "${MEDIACRAWLER_ROOT}/browser_data" ]]; then
    return 0
  fi

  ps_lines="$(ps -eo pid=,args= 2>/dev/null | awk -v marker="--user-data-dir=${cdp_user_data_dir}" '
    index($0, marker) > 0 && index($0, "chrome") > 0 {print $0}
  ')"
  if [[ -z "${ps_lines}" ]]; then
    return 0
  fi

  while IFS= read -r line; do
    [[ -z "${line}" ]] && continue
    pid="$(echo "${line}" | awk '{print $1}')"
    if [[ -n "${pid}" && "${pid}" != "$$" ]]; then
      pids+=("${pid}")
    fi
  done <<< "${ps_lines}"

  if [[ "${#pids[@]}" -eq 0 ]]; then
    return 0
  fi

  echo "[INFO] Found stale Zhihu CDP browser processes: ${pids[*]}"
  kill -TERM "${pids[@]}" 2>/dev/null || true
  sleep 1

  for pid in "${pids[@]}"; do
    if kill -0 "${pid}" 2>/dev/null; then
      remain+=("${pid}")
    fi
  done
  if [[ "${#remain[@]}" -gt 0 ]]; then
    echo "[INFO] Force killing stale Zhihu CDP browser processes: ${remain[*]}"
    kill -KILL "${remain[@]}" 2>/dev/null || true
  fi
}

trap on_terminate_signal INT TERM
trap on_pause_signal USR1
trap on_resume_signal USR2

ensure_runtime_layout() {
  local shared_mediacrawler="${TOOLS_ROOT}/external/MediaCrawler"
  mkdir -p "${RUNTIME_ROOT}/data/raw" "${RUNTIME_ROOT}/data/logs" "${RUNTIME_ROOT}/out/topic_monitor" "${RUNTIME_ROOT}/tools"
  mkdir -p "${ZHIHU_STATE_ROOT}/logs" "${ZHIHU_STATE_ROOT}/keyword_targets" "${ZHIHU_STATE_ROOT}/question_answer_targets"
  if [[ ! -d "${MEDIACRAWLER_ROOT}" ]]; then
    if [[ -d "${shared_mediacrawler}" ]]; then
      ln -sfn "${shared_mediacrawler}" "${MEDIACRAWLER_ROOT}"
      echo "[INFO] Linked MediaCrawler runtime: ${MEDIACRAWLER_ROOT} -> ${shared_mediacrawler}"
    fi
  fi
  if [[ ! -d "${MEDIACRAWLER_ROOT}" ]]; then
    echo "[ERR] MediaCrawler root not found: ${MEDIACRAWLER_ROOT}"
    echo "      请先准备运行时目录，或确认共享目录存在: ${shared_mediacrawler}"
    exit 2
  fi
}

extract_lookback_days() {
  local default_days="${ZHIHU_LOOKBACK_DAYS:-7}"
  local args=("$@")
  local i=0
  while [[ $i -lt ${#args[@]} ]]; do
    if [[ "${args[$i]}" == "--lookback-days" ]] && [[ $((i + 1)) -lt ${#args[@]} ]]; then
      echo "${args[$((i + 1))]}"
      return 0
    fi
    ((i += 1))
  done
  echo "${default_days}"
}

LOOKBACK_DAYS="$(extract_lookback_days "$@")"
MEDIACRAWLER_TIMEOUT_SECONDS="${ZHIHU_MEDIACRAWLER_TIMEOUT_SECONDS:-1800}"
MAX_KEYWORDS="${ZHIHU_CRAWL_MAX_KEYWORDS:-56}"
if ! [[ "${MAX_KEYWORDS}" =~ ^[0-9]+$ ]]; then
  MAX_KEYWORDS=56
fi
if [[ "${MAX_KEYWORDS}" -lt 1 ]]; then
  MAX_KEYWORDS=1
fi

export PYTHONUNBUFFERED=1
export PYTHONIOENCODING="${PYTHONIOENCODING:-utf-8}"
export TOPIC_ZHIHU_SEARCH_SORT="${TOPIC_ZHIHU_SEARCH_SORT:-upvoted_count}"
export TOPIC_ZHIHU_SEARCH_TIME="${TOPIC_ZHIHU_SEARCH_TIME:-a_week}"
export ZHIHU_PIPELINE_PRESET="${ZHIHU_PIPELINE_PRESET:-keyword_threshold}"
export ZHIHU_KEYWORD_TARGET_MIN_LIKE="${ZHIHU_KEYWORD_TARGET_MIN_LIKE:-${TOPIC_ZHIHU_MIN_VOTEUP:-0}}"
export ZHIHU_KEYWORD_TARGET_MIN_COMMENT="${ZHIHU_KEYWORD_TARGET_MIN_COMMENT:-${TOPIC_ZHIHU_MIN_COMMENT:-0}}"
export ZHIHU_KEYWORD_TARGET_MIN_COLLECT="${ZHIHU_KEYWORD_TARGET_MIN_COLLECT:-0}"
export ZHIHU_KEYWORD_TARGET_MIN_SHARE="${ZHIHU_KEYWORD_TARGET_MIN_SHARE:-0}"
export ZHIHU_QA_MIN_ANSWERS="${ZHIHU_QA_MIN_ANSWERS:-2}"
export TOPIC_ZHIHU_MIN_VOTEUP="${TOPIC_ZHIHU_MIN_VOTEUP:-${ZHIHU_KEYWORD_TARGET_MIN_LIKE}}"
export TOPIC_ZHIHU_MIN_COMMENT="${TOPIC_ZHIHU_MIN_COMMENT:-${ZHIHU_KEYWORD_TARGET_MIN_COMMENT}}"

ensure_runtime_layout
cleanup_stale_zhihu_cdp_browser

runner_cmd=(
  "${BUNDLE_PY}"
  "${BUNDLE_ROOT}/scripts/monitoring/run_topic_monitor_loop_linux.py"
  --config-path "${ZHIHU_CONFIG_PATH}"
  --runtime-root "${RUNTIME_ROOT}"
  --mediacrawler-root "${MEDIACRAWLER_ROOT}"
  --max-keywords "${MAX_KEYWORDS}"
  --mediacrawler-timeout-seconds "${MEDIACRAWLER_TIMEOUT_SECONDS}"
  --suppress-terminal-stage
)
if [[ -n "${ZHIHU_CRAWL_KEYWORDS_OVERRIDE:-}" ]]; then
  runner_cmd+=(--keyword-override-csv "${ZHIHU_CRAWL_KEYWORDS_OVERRIDE}")
fi
runner_cmd+=("$@")

set +e
setsid "${runner_cmd[@]}" &
RUNNER_PID=$!
wait_for_child_exit "${RUNNER_PID}"
run_exit=$?
RUNNER_PID=""
set -e

FILTER_OUTPUT_DIR="${ZHIHU_STATE_ROOT}/keyword_targets"
if [[ "${run_exit}" -ne 0 ]]; then
  emit_stage "target_filter" "skipped" "96" "跳过高质量筛选（主流程失败）"
else
  emit_stage "target_filter" "running" "92" "高质量筛选中"
  export RUNTIME_ROOT FILTER_OUTPUT_DIR
  set +e
  setsid "${BUNDLE_PY}" - <<'PY' &
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

raw_root = Path(os.environ.get("RUNTIME_ROOT", "")).expanduser().resolve() / "data" / "raw"
state_root = Path(os.environ.get("FILTER_OUTPUT_DIR", "")).expanduser().resolve()
profile_id = str(os.environ.get("ZHIHU_PROFILE_ID", "zhihu_run")).strip() or "zhihu_run"
profile_name = str(os.environ.get("ZHIHU_PROFILE_NAME", profile_id)).strip() or profile_id
keyword_csv = str(os.environ.get("ZHIHU_KEYWORD_TARGET_KEYWORDS", "")).strip()
min_like = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_LIKE", "0")).strip() or "0")
min_comment = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_COMMENT", "0")).strip() or "0")
min_collect = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_COLLECT", "0")).strip() or "0")
min_share = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_SHARE", "0")).strip() or "0")

if not raw_root.exists():
    raise SystemExit(f"raw-root not found: {raw_root}")


def to_int(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return 0
    try:
        return int(float(text))
    except Exception:
        m = re.search(r"-?\d+", text)
        return int(m.group(0)) if m else 0


def parse_keywords(csv_text: str) -> List[str]:
    if not csv_text:
        return []
    out: List[str] = []
    seen = set()
    for raw in csv_text.split(","):
        kw = raw.strip()
        if not kw:
            continue
        low = kw.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(kw)
    return out


def hit_keywords(row: Dict[str, Any], keywords: List[str]) -> List[str]:
    if not keywords:
        return []
    haystack = " ".join([
        str(row.get("title", "")),
        str(row.get("desc", "")),
        str(row.get("content_text", "")),
        str(row.get("source_keyword", "")),
    ]).lower()
    return [kw for kw in keywords if kw.lower() in haystack]


def pick_collect(row: Dict[str, Any], like_count: int) -> Tuple[int, bool]:
    keys = [
        "collect_count",
        "favorite_count",
        "favlists_count",
        "bookmark_count",
        "collected_count",
    ]
    for key in keys:
        if key in row:
            return to_int(row.get(key)), False
    return like_count, True


def pick_text(row: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in row:
            text = str(row.get(key, "")).strip()
            if text:
                return text
    return ""


def detect_content_type(row: Dict[str, Any], content_url: str) -> str:
    ctype = pick_text(row, "content_type", "item_type", "note_type", "type").lower()
    if ctype in {"answer", "article"}:
        return ctype
    url = content_url.lower()
    if "/question/" in url and "/answer/" in url:
        return "answer"
    if "zhuanlan.zhihu.com/p/" in url:
        return "article"
    return "unknown"


def parse_zhihu_ids_from_url(content_url: str) -> Tuple[str, str, str]:
    question_id = ""
    answer_id = ""
    article_id = ""
    if not content_url:
        return question_id, answer_id, article_id
    qam = re.search(r"/question/(\d+)/answer/(\d+)", content_url)
    if qam:
        question_id, answer_id = qam.group(1), qam.group(2)
        return question_id, answer_id, article_id
    qm = re.search(r"/question/(\d+)", content_url)
    if qm:
        question_id = qm.group(1)
    am = re.search(r"/answer/(\d+)", content_url)
    if am:
        answer_id = am.group(1)
    pm = re.search(r"/p/(\d+)", content_url)
    if pm:
        article_id = pm.group(1)
    return question_id, answer_id, article_id


def parse_author_id_from_link(author_link: str) -> str:
    if not author_link:
        return ""
    m = re.search(r"zhihu\.com/people/([^/?#]+)", author_link)
    return m.group(1) if m else ""


def pick_created_time(row: Dict[str, Any]) -> int:
    return to_int(
        row.get("created_time")
        or row.get("create_time")
        or row.get("created_at")
        or row.get("publish_time")
        or row.get("time")
        or 0
    )


keywords = parse_keywords(keyword_csv)
content_files = sorted([p for p in raw_root.rglob("*contents*.json") if p.is_file()])
scanned_rows = 0
matched_rows = 0
proxy_collect_rows = 0
results: Dict[str, Dict[str, Any]] = {}

for file_path in content_files:
    try:
        data = json.loads(file_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        continue
    if not isinstance(data, list):
        continue

    account_id = ""
    try:
        account_id = str(file_path.relative_to(raw_root).parts[0])
    except Exception:
        account_id = ""

    for row in data:
        if not isinstance(row, dict):
            continue
        scanned_rows += 1

        keyword_hits = hit_keywords(row, keywords)
        if keywords and not keyword_hits:
            continue

        like_count = to_int(row.get("voteup_count", row.get("liked_count", 0)))
        comment_count = to_int(row.get("comment_count", 0))
        collect_count, collect_is_proxy = pick_collect(row, like_count)
        share_count = to_int(row.get("share_count", 0))

        if like_count < min_like:
            continue
        if comment_count < min_comment:
            continue
        if collect_count < min_collect:
            continue
        if share_count < min_share:
            continue

        if collect_is_proxy:
            proxy_collect_rows += 1

        matched_rows += 1
        content_url = pick_text(row, "content_url", "url", "target_url")
        content_type = detect_content_type(row, content_url)
        question_id_from_url, answer_id_from_url, article_id_from_url = parse_zhihu_ids_from_url(content_url)

        content_id = (
            pick_text(row, "content_id", "answer_id", "article_id", "note_id")
            or answer_id_from_url
            or article_id_from_url
            or question_id_from_url
        )
        dedupe_key = content_id or f"{file_path}:{matched_rows}"
        author_link = pick_text(row, "user_link", "author_link")
        author_id = (
            pick_text(row, "author_id", "user_id", "uid", "author_token")
            or parse_author_id_from_link(author_link)
        )
        answer_id = pick_text(row, "answer_id") or answer_id_from_url
        question_id = pick_text(row, "question_id") or question_id_from_url
        question_title = pick_text(row, "question_title", "question_name")
        if not question_title and content_type == "answer":
            question_title = pick_text(row, "title")

        candidate = {
            "account_id": account_id,
            "content_id": content_id,
            "content_type": content_type,
            "title": pick_text(row, "title"),
            "desc": pick_text(row, "desc", "summary"),
            "content_text": pick_text(row, "content_text", "desc", "summary"),
            "content_url": content_url,
            "source_keyword": pick_text(row, "source_keyword"),
            # 预留字段：为后续“问题-回答”结构升级保留统一入口。
            "question_id": question_id,
            "question_title": question_title,
            "answer_id": answer_id,
            "answer_url": content_url if content_type == "answer" else "",
            "author_id": author_id,
            "author_name": pick_text(row, "author_name", "user_nickname", "nickname"),
            "keywords_hit": keyword_hits,
            "voteup_count": like_count,
            "comment_count": comment_count,
            "collect_count": collect_count,
            "collect_count_is_proxy": bool(collect_is_proxy),
            "share_count": share_count,
            "user_nickname": pick_text(row, "user_nickname", "author_name", "nickname"),
            "user_link": author_link,
            "created_time": pick_created_time(row),
            "source_file": str(file_path),
        }
        old = results.get(dedupe_key)
        if old is None:
            results[dedupe_key] = candidate
            continue
        old_rank = (
            to_int(old.get("voteup_count", 0)),
            to_int(old.get("comment_count", 0)),
            to_int(old.get("collect_count", 0)),
            to_int(old.get("share_count", 0)),
            to_int(old.get("created_time", 0)),
        )
        new_rank = (
            like_count,
            comment_count,
            collect_count,
            share_count,
            to_int(candidate.get("created_time", 0)),
        )
        if new_rank > old_rank:
            results[dedupe_key] = candidate

sorted_targets = sorted(
    results.values(),
    key=lambda item: (
        to_int(item.get("voteup_count", 0)),
        to_int(item.get("comment_count", 0)),
        to_int(item.get("collect_count", 0)),
        to_int(item.get("share_count", 0)),
        to_int(item.get("created_time", 0)),
    ),
    reverse=True,
)

output_dir = state_root / profile_id
output_dir.mkdir(parents=True, exist_ok=True)
ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
output_path = output_dir / f"keyword_targets_{ts}.json"
latest_path = output_dir / "latest.json"

payload = {
    "generated_at": dt.datetime.now().replace(microsecond=0).isoformat(),
    "profile_id": profile_id,
    "profile_name": profile_name,
    "keywords": keywords,
    "thresholds": {
        "min_like_count": min_like,
        "min_comment_count": min_comment,
        "min_collect_count": min_collect,
        "min_share_count": min_share,
    },
    "scanned_files": len(content_files),
    "scanned_rows": scanned_rows,
    "matched_rows_before_dedup": matched_rows,
    "matched_rows_after_dedup": len(sorted_targets),
    "collect_proxy_rows": proxy_collect_rows,
    "targets": sorted_targets,
}
text = json.dumps(payload, ensure_ascii=False, indent=2)
output_path.write_text(text, encoding="utf-8")
latest_path.write_text(text, encoding="utf-8")

print(f"[OK] zhihu keyword target filter finished: {output_path}")
print(f"[INFO] scanned_files={len(content_files)} scanned_rows={scanned_rows} matched={len(sorted_targets)} collect_proxy_rows={proxy_collect_rows}")
PY
  FILTER_PID=$!
  wait_for_child_exit "${FILTER_PID}"
  filter_exit=$?
  FILTER_PID=""
  set -e

  if [[ "${filter_exit}" -ne 0 ]]; then
    emit_stage "target_filter" "failed" "96" "高质量筛选失败"
    echo "[WARN] zhihu keyword target filter failed with exit code ${filter_exit}"
    if [[ "${ZHIHU_FILTER_REQUIRED:-0}" == "1" ]] && [[ "${run_exit}" -eq 0 ]]; then
      run_exit="${filter_exit}"
    fi
  else
    emit_stage "target_filter" "success" "96" "高质量筛选完成"
  fi
fi

QA_OUTPUT_DIR="${ZHIHU_STATE_ROOT}/question_answer_targets"
if [[ "${ZHIHU_PIPELINE_PRESET}" != "question_answer" ]]; then
  emit_stage "qa_bundle" "skipped" "97" "非问答模式，跳过问题-回答聚合"
elif [[ "${run_exit}" -ne 0 ]]; then
  emit_stage "qa_bundle" "skipped" "97" "跳过问题-回答聚合（主流程失败）"
else
  emit_stage "qa_bundle" "running" "97" "问题-回答聚合中"
  export RUNTIME_ROOT QA_OUTPUT_DIR
  set +e
  setsid "${BUNDLE_PY}" - <<'PY' &
import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Tuple

raw_root = Path(os.environ.get("RUNTIME_ROOT", "")).expanduser().resolve() / "data" / "raw"
state_root = Path(os.environ.get("QA_OUTPUT_DIR", "")).expanduser().resolve()
profile_id = str(os.environ.get("ZHIHU_PROFILE_ID", "zhihu_qa")).strip() or "zhihu_qa"
profile_name = str(os.environ.get("ZHIHU_PROFILE_NAME", profile_id)).strip() or profile_id
keyword_csv = str(os.environ.get("ZHIHU_KEYWORD_TARGET_KEYWORDS", "")).strip()
min_like = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_LIKE", "0")).strip() or "0")
min_comment = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_COMMENT", "0")).strip() or "0")
min_collect = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_COLLECT", "0")).strip() or "0")
min_share = int(str(os.environ.get("ZHIHU_KEYWORD_TARGET_MIN_SHARE", "0")).strip() or "0")
min_answers = int(str(os.environ.get("ZHIHU_QA_MIN_ANSWERS", "2")).strip() or "2")
if min_answers < 1:
    min_answers = 1

if not raw_root.exists():
    raise SystemExit(f"raw-root not found: {raw_root}")


def to_int(value: Any) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    text = str(value).strip().replace(",", "")
    if not text:
        return 0
    try:
        return int(float(text))
    except Exception:
        m = re.search(r"-?\d+", text)
        return int(m.group(0)) if m else 0


def parse_keywords(csv_text: str) -> List[str]:
    if not csv_text:
        return []
    out: List[str] = []
    seen = set()
    for raw in csv_text.split(","):
        kw = raw.strip()
        if not kw:
            continue
        low = kw.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(kw)
    return out


def pick_text(row: Dict[str, Any], *keys: str) -> str:
    for key in keys:
        if key in row:
            text = str(row.get(key, "")).strip()
            if text:
                return text
    return ""


def parse_zhihu_ids_from_url(content_url: str) -> Tuple[str, str]:
    question_id = ""
    answer_id = ""
    if not content_url:
        return question_id, answer_id
    qam = re.search(r"/question/(\d+)/answer/(\d+)", content_url)
    if qam:
        return qam.group(1), qam.group(2)
    qm = re.search(r"/question/(\d+)", content_url)
    if qm:
        question_id = qm.group(1)
    am = re.search(r"/answer/(\d+)", content_url)
    if am:
        answer_id = am.group(1)
    return question_id, answer_id


def parse_author_id_from_link(author_link: str) -> str:
    if not author_link:
        return ""
    m = re.search(r"zhihu\.com/people/([^/?#]+)", author_link)
    return m.group(1) if m else ""


def pick_collect(row: Dict[str, Any], like_count: int) -> int:
    keys = [
        "collect_count",
        "favorite_count",
        "favorites_count",
        "zfav_count",
        "favlists_count",
        "bookmark_count",
        "collected_count",
    ]
    for key in keys:
        if key in row:
            return to_int(row.get(key))
    return like_count


def hit_keywords(row: Dict[str, Any], keywords: List[str]) -> List[str]:
    if not keywords:
        return []
    question = row.get("question")
    question_title = ""
    if isinstance(question, dict):
        question_title = str(question.get("name") or question.get("title") or "").strip()
    haystack = " ".join(
        [
            pick_text(row, "title", "desc", "content_text", "source_keyword"),
            question_title,
        ]
    ).lower()
    return [kw for kw in keywords if kw.lower() in haystack]


def detect_answer_row(row: Dict[str, Any], content_url: str, answer_id: str) -> bool:
    ctype = pick_text(row, "content_type", "item_type", "type").lower()
    if ctype == "answer":
        return True
    if answer_id:
        return True
    return "/answer/" in content_url.lower()


def pick_created_time(row: Dict[str, Any]) -> int:
    return to_int(
        row.get("created_time")
        or row.get("create_time")
        or row.get("created_at")
        or row.get("publish_time")
        or row.get("time")
        or 0
    )


keywords = parse_keywords(keyword_csv)
content_files = sorted([p for p in raw_root.rglob("*contents*.json") if p.is_file()])
scanned_rows = 0
matched_answer_rows = 0

question_groups: Dict[str, Dict[str, Any]] = {}
for file_path in content_files:
    try:
        data = json.loads(file_path.read_text(encoding="utf-8", errors="replace"))
    except Exception:
        continue
    if not isinstance(data, list):
        continue

    account_id = ""
    try:
        account_id = str(file_path.relative_to(raw_root).parts[0])
    except Exception:
        account_id = ""

    for row in data:
        if not isinstance(row, dict):
            continue
        scanned_rows += 1
        keyword_hits = hit_keywords(row, keywords)
        if keywords and not keyword_hits:
            continue

        content_url = pick_text(row, "content_url", "url", "target_url")
        question_id_from_url, answer_id_from_url = parse_zhihu_ids_from_url(content_url)

        question_obj = row.get("question") if isinstance(row.get("question"), dict) else {}
        question_id = pick_text(row, "question_id") or str(question_obj.get("id", "")).strip() or question_id_from_url
        question_title = (
            pick_text(row, "question_title", "question_name")
            or str(question_obj.get("name", "")).strip()
            or str(question_obj.get("title", "")).strip()
            or pick_text(row, "title")
        )
        answer_id = pick_text(row, "answer_id", "content_id") or answer_id_from_url
        if not detect_answer_row(row, content_url, answer_id):
            continue
        if not question_id and not question_title:
            continue

        like_count = to_int(row.get("voteup_count", row.get("liked_count", 0)))
        comment_count = to_int(row.get("comment_count", 0))
        collect_count = pick_collect(row, like_count)
        share_count = to_int(row.get("share_count", 0))

        if like_count < min_like:
            continue
        if comment_count < min_comment:
            continue
        if collect_count < min_collect:
            continue
        if share_count < min_share:
            continue

        matched_answer_rows += 1
        question_key = question_id or f"question_title:{question_title}"
        group = question_groups.get(question_key)
        if group is None:
            group = {
                "question_id": question_id,
                "question_title": question_title,
                "question_url": f"https://www.zhihu.com/question/{question_id}" if question_id else "",
                "keywords_hit": [],
                "answers": [],
                "_answer_keys": set(),
                "_source_files": set(),
                "stats": {
                    "max_voteup_count": 0,
                    "max_comment_count": 0,
                    "total_voteup_count": 0,
                    "total_comment_count": 0,
                },
            }
            question_groups[question_key] = group

        for kw in keyword_hits:
            if kw not in group["keywords_hit"]:
                group["keywords_hit"].append(kw)

        author_link = pick_text(row, "user_link", "author_link")
        author_id = (
            pick_text(row, "author_id", "user_id", "uid", "author_token")
            or parse_author_id_from_link(author_link)
        )
        answer_key = answer_id or content_url or f"{file_path}:{matched_answer_rows}"
        if answer_key in group["_answer_keys"]:
            continue
        group["_answer_keys"].add(answer_key)
        group["_source_files"].add(str(file_path))

        group["answers"].append(
            {
                "answer_id": answer_id,
                "answer_url": content_url,
                "author_id": author_id,
                "author_name": pick_text(row, "author_name", "user_nickname", "nickname"),
                "title": pick_text(row, "title"),
                "content_text": pick_text(row, "content_text", "desc", "summary"),
                "voteup_count": like_count,
                "comment_count": comment_count,
                "collect_count": collect_count,
                "share_count": share_count,
                "created_time": pick_created_time(row),
                "account_id": account_id,
                "source_keyword": pick_text(row, "source_keyword"),
            }
        )

        stats = group["stats"]
        stats["max_voteup_count"] = max(stats["max_voteup_count"], like_count)
        stats["max_comment_count"] = max(stats["max_comment_count"], comment_count)
        stats["total_voteup_count"] += like_count
        stats["total_comment_count"] += comment_count

questions_all: List[Dict[str, Any]] = []
for group in question_groups.values():
    answers = list(group["answers"])
    answers.sort(
        key=lambda item: (
            to_int(item.get("voteup_count", 0)),
            to_int(item.get("comment_count", 0)),
            to_int(item.get("collect_count", 0)),
            to_int(item.get("share_count", 0)),
            to_int(item.get("created_time", 0)),
        ),
        reverse=True,
    )
    question_item = {
        "question_id": group["question_id"],
        "question_title": group["question_title"],
        "question_url": group["question_url"],
        "keywords_hit": group["keywords_hit"],
        "answer_count": len(answers),
        "stats": group["stats"],
        "source_files": sorted(group["_source_files"]),
        "answers": answers,
    }
    questions_all.append(question_item)

questions_filtered = [q for q in questions_all if int(q.get("answer_count", 0)) >= min_answers]
questions_filtered.sort(
    key=lambda q: (
        int(q.get("answer_count", 0)),
        to_int((q.get("stats") or {}).get("max_voteup_count", 0)),
        to_int((q.get("stats") or {}).get("total_comment_count", 0)),
        to_int((q.get("stats") or {}).get("total_voteup_count", 0)),
    ),
    reverse=True,
)

output_dir = state_root / profile_id
output_dir.mkdir(parents=True, exist_ok=True)
ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
output_path = output_dir / f"question_answer_targets_{ts}.json"
latest_path = output_dir / "latest.json"

payload = {
    "generated_at": dt.datetime.now().replace(microsecond=0).isoformat(),
    "profile_id": profile_id,
    "profile_name": profile_name,
    "mode": "question_answer",
    "keywords": keywords,
    "thresholds": {
        "min_like_count": min_like,
        "min_comment_count": min_comment,
        "min_collect_count": min_collect,
        "min_share_count": min_share,
    },
    "min_answers_per_question": min_answers,
    "scanned_files": len(content_files),
    "scanned_rows": scanned_rows,
    "matched_answer_rows_before_group": matched_answer_rows,
    "question_count_before_min_answers": len(questions_all),
    "question_count_after_min_answers": len(questions_filtered),
    "questions": questions_filtered,
}
text = json.dumps(payload, ensure_ascii=False, indent=2)
output_path.write_text(text, encoding="utf-8")
latest_path.write_text(text, encoding="utf-8")

print(f"[OK] zhihu question-answer bundle finished: {output_path}")
print(
    "[INFO] "
    f"scanned_files={len(content_files)} "
    f"scanned_rows={scanned_rows} "
    f"matched_answer_rows={matched_answer_rows} "
    f"questions={len(questions_filtered)} "
    f"min_answers={min_answers}"
)
PY
  FILTER_PID=$!
  wait_for_child_exit "${FILTER_PID}"
  qa_exit=$?
  FILTER_PID=""
  set -e

  if [[ "${qa_exit}" -ne 0 ]]; then
    emit_stage "qa_bundle" "failed" "97" "问题-回答聚合失败"
    echo "[WARN] zhihu question-answer bundle failed with exit code ${qa_exit}"
    if [[ "${ZHIHU_FILTER_REQUIRED:-0}" == "1" ]] && [[ "${run_exit}" -eq 0 ]]; then
      run_exit="${qa_exit}"
    fi
  else
    emit_stage "qa_bundle" "success" "97" "问题-回答聚合完成"
  fi
fi

emit_stage "assemble" "running" "98" "汇总运行结果"
if [[ "${run_exit}" -eq 0 ]]; then
  emit_stage "completed" "success" "100" "任务已完成"
else
  emit_stage "completed" "failed" "100" "任务失败"
fi

exit "${run_exit}"
