#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Mock topic monitor loop for the public Zhihu demo.")
    parser.add_argument("--config-path", required=True)
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--mediacrawler-root", required=True)
    parser.add_argument("--max-keywords", default="20")
    parser.add_argument("--mediacrawler-timeout-seconds", default="1800")
    parser.add_argument("--suppress-terminal-stage", action="store_true")
    parser.add_argument("--keyword-override-csv", default="")
    parser.add_argument("--account-id", default="")
    parser.add_argument("--lookback-days", default="7")
    parser.add_argument("--skip-creator-tracking", action="store_true")
    parser.add_argument("extra", nargs="*")
    return parser.parse_args()


def emit(stage: str, status: str, progress: int, text: str) -> None:
    print(f"[STAGE] {stage}|{status}|{progress}|{text}", flush=True)


def main() -> int:
    args = parse_args()
    runtime_root = Path(args.runtime_root).expanduser().resolve()
    raw_dir = runtime_root / "data" / "raw" / (args.account_id or "demo_zhihu_account")
    raw_dir.mkdir(parents=True, exist_ok=True)

    keywords = [x.strip() for x in args.keyword_override_csv.split(",") if x.strip()]
    if not keywords:
        keywords = ["AI tools", "creator workflow", "productivity"]

    emit("bootstrap", "running", 10, "loading local demo configuration")
    time.sleep(0.1)
    emit("collect", "running", 35, "writing mock Zhihu content rows")

    rows = []
    for idx, keyword in enumerate(keywords, start=1):
        rows.append(
            {
                "source_platform": "zhihu",
                "source_keyword": keyword,
                "title": f"{keyword}: a practical workflow question",
                "desc": f"Demo discussion about {keyword} for local topic monitoring.",
                "content_text": f"This sample row shows how a Zhihu answer can be normalized for {keyword}.",
                "content_url": f"https://www.zhihu.com/question/100000{idx}/answer/200000{idx}",
                "author_name": f"Demo Author {idx}",
                "author_link": f"https://www.zhihu.com/people/demo-author-{idx}",
                "liked_count": 120 + idx * 10,
                "comment_count": 25 + idx,
                "collect_count": 60 + idx,
                "share_count": 5,
                "created_time": int(time.time()) - idx * 3600,
            }
        )

    output_path = raw_dir / "zhihu_contents_demo.json"
    output_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    emit("collect", "success", 75, f"mock rows written: {output_path}")
    emit("finalize", "success", 90, "mock pipeline completed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
