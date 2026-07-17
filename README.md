# Zhihu Topic Collector

Zhihu Topic Collector is a local-first desktop wrapper for running Zhihu topic collection workflows, reviewing task progress, and keeping high-signal candidate answers in a structured local workspace.

It is designed for creators, researchers, and small teams who monitor recurring topics, compare keyword groups, and turn public discussion signals into a more useful research queue.

## Highlights

- Desktop control panel for repeatable Zhihu collection profiles
- Three workflow presets: single account, keyword threshold, and question-answer aggregation
- Local run history, task logs, runtime metrics, pause/resume/stop controls
- Threshold filters for likes, comments, collects, shares, and answer count
- Example configuration and mock pipeline included for a clean first run
- Real collection backend stays replaceable: connect your own local MediaCrawler/topic-monitor pipeline when needed

## What This Repository Contains

This public version contains the app shell, command builder, configuration model, local runner, example configuration, and a mock backend.

It does not include private cookies, real account configuration, raw crawl output, personal logs, or any production runtime data.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m zhihu_monitor_app.app
```

The default app config points to `examples/app_config.example.json` and runs the bundled mock pipeline, so the interface can be tested without a real Zhihu account or crawler.

You can also run the demo pipeline directly:

```bash
./run_zhihu_collect_linux.sh --keyword-override-csv "AI tools,creator workflow,productivity"
```

## Real Pipeline Integration

For real collection, keep credentials and runtime data outside Git and override these paths locally:

```bash
export BUNDLE_ROOT="/path/to/your/topic-monitor-bundle"
export RUNTIME_ROOT="/path/to/your/runtime"
export MEDIACRAWLER_ROOT="/path/to/your/MediaCrawler"
export ZHIHU_CONFIG_PATH="/path/to/your/private/topic_monitor_accounts.zhihu.json"
export ZHIHU_STATE_ROOT="/path/to/your/state"
./run_zhihu_collect_linux.sh
```

The runner forwards profile settings through environment variables such as `ZHIHU_PIPELINE_PRESET`, `ZHIHU_CRAWL_KEYWORDS_OVERRIDE`, `TOPIC_ZHIHU_MIN_VOTEUP`, and `TOPIC_ZHIHU_MIN_COMMENT`.

## Privacy

This app runs locally. It does not include account login, cloud sync, remote upload, analytics, or telemetry.

Do not commit real platform credentials, cookies, account lists, raw crawl data, runtime logs, or personal output files.

The public examples use mock scripts and dummy data only.

## Repository Layout

```text
zhihu_monitor_app/                 Desktop app package
run_zhihu_collect_linux.sh          Local runner used by the app
examples/app_config.example.json    Safe demo app configuration
examples/mock_bundle/               Mock topic-monitor backend
examples/topic_monitor_accounts.example.json
runtime/                            Ignored local runtime output
state/                              Ignored local logs and history
```

## License

MIT
