from __future__ import annotations

import datetime as dt
import json
import os
import re
import shlex
import signal
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Qt, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.command_builder import BuiltCommand, CommandBuildError, build_command
from ..core.config_manager import AppConfig, ConfigError, load_app_config, save_app_config
from ..core.models import (
    ExecutionConfig,
    KeywordTargetConfig,
    PipelineConfig,
    ProfileConfig,
    RunRecord,
)
from ..core.preflight import run_preflight_checks
from ..core.run_history import append_history, load_history
from ..version_info import APP_VERSION

PRESET_ITEMS: List[Tuple[str, str]] = [
    ("单账号模式", "single_account"),
    ("关键词模式（命中+阈值）", "keyword_threshold"),
    ("问题-回答模式（聚合）", "question_answer"),
]
PRESET_CN: Dict[str, str] = {value: label for label, value in PRESET_ITEMS}

COLLECT_LOOKBACK_ITEMS: List[Tuple[str, int]] = [
    ("仅当天（1天）", 1),
    ("最近 3 天", 3),
    ("最近 7 天", 7),
    ("最近 30 天", 30),
]

RESULT_TYPE_ITEMS: List[Tuple[str, str]] = [
    ("原始采集 JSON", "raw_json"),
    ("关键词命中目标", "keyword_targets"),
    ("问题-回答目标", "question_answer_targets"),
    ("运行汇总", "runs"),
    ("运行日志", "logs"),
]

RESULT_SORT_ITEMS: List[Tuple[str, str]] = [
    ("最新优先", "mtime_desc"),
    ("最早优先", "mtime_asc"),
    ("体积大到小", "size_desc"),
    ("体积小到大", "size_asc"),
]

RESULT_RECENT_ITEMS: List[Tuple[str, int]] = [
    ("全部时间", 0),
    ("最近 1 天", 1),
    ("最近 3 天", 3),
    ("最近 7 天", 7),
    ("最近 30 天", 30),
]

STATUS_CN: Dict[str, str] = {
    "idle": "空闲",
    "running": "运行中",
    "paused": "已暂停",
    "success": "成功",
    "failed": "失败",
    "cancelled": "已取消",
}

STATUS_STYLE: Dict[str, str] = {
    "idle": "color: #a7b1bd; font-weight: 700;",
    "running": "color: #5daafc; font-weight: 700;",
    "paused": "color: #ffb84d; font-weight: 700;",
    "success": "color: #39c875; font-weight: 700;",
    "failed": "color: #ff6b6b; font-weight: 700;",
    "cancelled": "color: #f4b400; font-weight: 700;",
    "retry": "color: #ffd166; font-weight: 700;",
}

STAGE_STATUS_CN: Dict[str, str] = {
    "running": "进行中",
    "success": "已完成",
    "failed": "失败",
    "skipped": "已跳过",
    "cancelled": "已取消",
}

STAGE_STYLE: Dict[str, str] = {
    "running": "color: #5daafc; font-weight: 700;",
    "success": "color: #39c875; font-weight: 700;",
    "failed": "color: #ff6b6b; font-weight: 700;",
    "skipped": "color: #a7b1bd; font-weight: 700;",
    "cancelled": "color: #f4b400; font-weight: 700;",
}

SERVICE_MAIN = "topic-monitor-collector.service"
METRICS_REFRESH_MS = 6000


def _now_iso() -> str:
    return dt.datetime.now().replace(microsecond=0).isoformat()


def _seconds_between(start_iso: str, end_iso: str) -> float:
    try:
        start_dt = dt.datetime.fromisoformat(start_iso)
        end_dt = dt.datetime.fromisoformat(end_iso)
        return round((end_dt - start_dt).total_seconds(), 3)
    except Exception:
        return 0.0


def _elide_middle(text: str, max_len: int = 120) -> str:
    if len(text) <= max_len:
        return text
    keep = max_len // 2 - 2
    return f"{text[:keep]}...{text[-keep:]}"


def _parse_items(text: str) -> List[str]:
    if not text.strip():
        return []
    normalized = text.replace(",", "\n")
    out: List[str] = []
    seen: set[str] = set()
    for line in normalized.splitlines():
        value = line.strip()
        if not value:
            continue
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _format_duration_mmss(seconds: float) -> str:
    secs = max(0, int(seconds))
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


class MainWindow(QMainWindow):
    def __init__(self, config_path: Path) -> None:
        super().__init__()
        self.setWindowTitle(f"知乎采集器应用 v{APP_VERSION} (Phase 7)")
        self.resize(1660, 1020)

        self.config_path = config_path
        self.app_cfg: AppConfig = load_app_config(config_path)
        self.profiles: List[ProfileConfig] = list(self.app_cfg.profiles)
        if not self.profiles:
            raise ConfigError("配置中没有可用 profile")

        self.history_path = self.app_cfg.workspace.state_root / "run_history.json"
        self.logs_dir = self.app_cfg.workspace.state_root / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.history_rows: List[RunRecord] = []
        self.result_all_paths: List[Path] = []
        self.result_visible_paths: List[Path] = []

        self.current_process: Optional[QProcess] = None
        self.current_started_at: str = ""
        self.current_run_id: str = ""
        self.current_log_path: Optional[Path] = None
        self.active_profile_for_run: Optional[ProfileConfig] = None
        self.active_built_command: Optional[BuiltCommand] = None
        self.current_task_snapshot_dir: Optional[Path] = None
        self.current_task_snapshot_meta: Optional[Path] = None
        self.current_task_snapshot_started_at: str = ""
        self.discard_snapshot_dir: Optional[Path] = None
        self.discard_snapshot_run_id: str = ""
        self.discard_snapshot_status: str = ""
        self.current_retry_count: int = 0
        self.pending_retry_timer: Optional[QTimer] = None
        self.stop_requested: bool = False
        self.is_paused: bool = False
        self.run_started_monotonic: float = 0.0
        self.stage_started_monotonic: float = 0.0
        self.metrics_baseline_notes: int = 0
        self.metrics_baseline_comments: int = 0
        self.metrics_notes: int = 0
        self.metrics_comments: int = 0
        self.metrics_last_total: int = 0
        self.metrics_last_sample_ts: float = 0.0
        self.metrics_speed_per_min: float = 0.0
        self.metrics_success_count: int = 0
        self.metrics_failed_count: int = 0
        self.metrics_skipped_count: int = 0
        self.stage_terminal_status_map: Dict[str, str] = {}
        self.metrics_timer = QTimer(self)
        self.metrics_timer.setInterval(METRICS_REFRESH_MS)
        self.metrics_timer.timeout.connect(self._refresh_run_metrics_tick)
        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.setInterval(1000)
        self.elapsed_timer.timeout.connect(self._refresh_elapsed_labels_tick)

        self.profile_combo = QComboBox()
        self.status_label = QLabel("状态：空闲")
        self.status_label.setStyleSheet(STATUS_STYLE["idle"])
        self.config_label = QLabel()
        self.config_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.stage_label = QLabel("当前阶段：待开始")
        self.stage_label.setStyleSheet(STAGE_STYLE["skipped"])
        self.stage_detail_label = QLabel("阶段详情：等待任务启动")
        self.stage_progress = QProgressBar()
        self.stage_progress.setRange(0, 100)
        self.stage_progress.setValue(0)
        self.stage_progress.setFormat("%p%")
        self.stage_progress.setTextVisible(True)
        self.current_stage_key: str = ""
        self.last_non_terminal_progress: int = 0
        self.discard_status_label = QLabel("无可丢弃残缺数据")
        self.discard_status_label.setStyleSheet("color: #a7b1bd;")
        self.discard_failed_btn = QPushButton("丢弃本次已下载数据")
        self.discard_failed_btn.setEnabled(False)
        self.metrics_notes_label = QLabel("0 条")
        self.metrics_comments_label = QLabel("0 条")
        self.metrics_outcome_label = QLabel("成功 0 / 失败 0 / 跳过 0")
        self.metrics_speed_label = QLabel("0.0 条/分钟")
        self.metrics_stage_elapsed_label = QLabel("00:00")
        self.metrics_total_elapsed_label = QLabel("00:00")

        self.start_btn = QPushButton("启动任务")
        self.pause_btn = QPushButton("暂停任务")
        self.pause_btn.setEnabled(False)
        self.stop_btn = QPushButton("停止任务")
        self.stop_btn.setEnabled(False)
        self.clear_log_btn = QPushButton("清空日志")

        self.open_config_btn = QPushButton("打开配置文件")
        self.choose_config_btn = QPushButton("切换配置文件")
        self.reload_config_btn = QPushButton("重新加载配置")

        self.open_runtime_btn = QPushButton("打开运行目录")
        self.open_logs_btn = QPushButton("打开日志目录")
        self.open_state_btn = QPushButton("打开状态目录")
        self.open_bundle_btn = QPushButton("打开 Bundle 目录")

        self.cfg_name_edit = QLineEdit()
        self.cfg_enabled_check = QCheckBox("启用当前配置")
        self.cfg_preset_combo = QComboBox()
        for label, value in PRESET_ITEMS:
            self.cfg_preset_combo.addItem(label, value)
        self.cfg_accounts_edit = QLineEdit()
        self.cfg_accounts_edit.setPlaceholderText("账号ID（逗号或换行分隔）")
        self.cfg_collect_lookback_combo = QComboBox()
        for label, days in COLLECT_LOOKBACK_ITEMS:
            self.cfg_collect_lookback_combo.addItem(label, days)
        self.cfg_max_notes_per_keyword_spin = QSpinBox()
        self.cfg_max_notes_per_keyword_spin.setRange(20, 10000)
        self.cfg_max_notes_per_keyword_spin.setSingleStep(10)
        self.cfg_max_notes_per_keyword_spin.setSuffix(" 条/关键词")

        self.cfg_keyword_list_edit = QPlainTextEdit()
        self.cfg_keyword_list_edit.setMaximumHeight(88)
        self.cfg_keyword_list_edit.setPlaceholderText("每行或逗号分隔关键词")
        self.cfg_keywords_from_clipboard_btn = QPushButton("从剪贴板导入")
        self.cfg_keywords_from_file_btn = QPushButton("从文件导入")
        self.cfg_keyword_tools_wrap = QWidget()
        self.cfg_keyword_tools_row = QHBoxLayout(self.cfg_keyword_tools_wrap)
        self.cfg_keyword_tools_row.setContentsMargins(0, 0, 0, 0)
        self.cfg_keyword_tools_row.addWidget(self.cfg_keywords_from_clipboard_btn)
        self.cfg_keyword_tools_row.addWidget(self.cfg_keywords_from_file_btn)
        self.cfg_keyword_tools_row.addStretch(1)

        self.cfg_min_like_spin = QSpinBox()
        self.cfg_min_like_spin.setRange(0, 1_000_000_000)
        self.cfg_min_like_spin.setSuffix(" 次")
        self.cfg_min_comment_spin = QSpinBox()
        self.cfg_min_comment_spin.setRange(0, 1_000_000_000)
        self.cfg_min_comment_spin.setSuffix(" 条")
        self.cfg_min_collect_spin = QSpinBox()
        self.cfg_min_collect_spin.setRange(0, 1_000_000_000)
        self.cfg_min_collect_spin.setSuffix(" 次")
        self.cfg_min_share_spin = QSpinBox()
        self.cfg_min_share_spin.setRange(0, 1_000_000_000)
        self.cfg_min_share_spin.setSuffix(" 次")
        self.cfg_min_answers_per_question_spin = QSpinBox()
        self.cfg_min_answers_per_question_spin.setRange(1, 100)
        self.cfg_min_answers_per_question_spin.setSuffix(" 条/问题")

        self.cfg_validate_btn = QPushButton("校验当前编辑")
        self.cfg_save_btn = QPushButton("保存并应用到配置文件")
        self.cfg_reset_btn = QPushButton("放弃修改并重载当前配置")

        self.profile_detail = QPlainTextEdit()
        self.profile_detail.setReadOnly(True)
        self.profile_detail.setMaximumHeight(170)

        self.log_edit = QPlainTextEdit()
        self.log_edit.setReadOnly(True)
        self.log_edit.setLineWrapMode(QPlainTextEdit.NoWrap)

        self.result_type_combo = QComboBox()
        for label, value in RESULT_TYPE_ITEMS:
            self.result_type_combo.addItem(label, value)
        self.result_sort_combo = QComboBox()
        for label, value in RESULT_SORT_ITEMS:
            self.result_sort_combo.addItem(label, value)
        self.result_recent_combo = QComboBox()
        for label, days in RESULT_RECENT_ITEMS:
            self.result_recent_combo.addItem(label, days)
        self.result_keyword_edit = QLineEdit()
        self.result_keyword_edit.setPlaceholderText("输入关键词过滤路径或文件名")
        self.result_refresh_btn = QPushButton("刷新结果列表")
        self.result_list = QListWidget()
        self.result_detail_edit = QPlainTextEdit()
        self.result_detail_edit.setReadOnly(True)
        self.result_detail_edit.setMaximumHeight(160)

        self.result_export_dir_edit = QLineEdit(str(self.app_cfg.workspace.state_root / "exports"))
        self.result_choose_export_dir_btn = QPushButton("选择导出目录")
        self.result_open_selected_btn = QPushButton("打开所选文件")
        self.result_open_parent_btn = QPushButton("打开所在目录")
        self.result_export_selected_btn = QPushButton("导出所选文件")
        self.result_export_filtered_btn = QPushButton("导出当前筛选结果")

        self.svc_install_btn = QPushButton("安装守护服务")
        self.svc_uninstall_btn = QPushButton("卸载守护服务")
        self.svc_status_btn = QPushButton("查询服务状态")
        self.svc_start_btn = QPushButton("启动服务")
        self.svc_stop_btn = QPushButton("停止服务")
        self.svc_restart_btn = QPushButton("重启服务")
        self.health_check_btn = QPushButton("运行健康检查")
        self.health_script_btn = QPushButton("运行状态脚本检查")
        self.stability_output_edit = QPlainTextEdit()
        self.stability_output_edit.setReadOnly(True)
        self.stability_output_edit.setMaximumHeight(170)

        self.history_list = QListWidget()
        self.history_detail = QPlainTextEdit()
        self.history_detail.setReadOnly(True)
        self.history_detail.setMaximumHeight(150)

        self._config_widgets: List[QWidget] = [
            self.cfg_name_edit,
            self.cfg_enabled_check,
            self.cfg_preset_combo,
            self.cfg_accounts_edit,
            self.cfg_collect_lookback_combo,
            self.cfg_max_notes_per_keyword_spin,
            self.cfg_keyword_list_edit,
            self.cfg_keyword_tools_wrap,
            self.cfg_min_like_spin,
            self.cfg_min_comment_spin,
            self.cfg_min_collect_spin,
            self.cfg_min_share_spin,
            self.cfg_min_answers_per_question_spin,
            self.cfg_validate_btn,
            self.cfg_save_btn,
            self.cfg_reset_btn,
            self.choose_config_btn,
            self.reload_config_btn,
        ]

        self._build_layout()
        self._bind_events()

        self._sync_profile_combo_items()
        self._update_config_label()
        self._set_status_display("空闲", "idle", notify=False)
        self._update_discard_status_ui()
        self._reset_run_metrics()
        self._load_form_from_selected_profile()
        self._load_profile_summary()
        self._reload_history()
        self._refresh_results()
        self._update_result_action_buttons()
        self._run_health_check(log_to_panel=False)

        # Guard against stale disabled state after short-lived subprocess exits.
        self.ui_guard_timer = QTimer(self)
        self.ui_guard_timer.setInterval(1500)
        self.ui_guard_timer.timeout.connect(self._ensure_editable_when_idle)
        self.ui_guard_timer.start()
        self.statusBar().showMessage("就绪", 2500)

    def _build_layout(self) -> None:
        root = QWidget()
        self.setCentralWidget(root)

        top_box = QGroupBox("任务控制")
        top_layout = QFormLayout(top_box)
        top_layout.addRow("运行配置", self.profile_combo)
        top_layout.addRow("配置文件", self.config_label)
        top_layout.addRow("状态", self.status_label)
        top_layout.addRow("当前阶段", self.stage_label)
        top_layout.addRow("阶段进度", self.stage_progress)
        top_layout.addRow("", self.stage_detail_label)
        top_layout.addRow("已采集笔记数", self.metrics_notes_label)
        top_layout.addRow("已采集评论数", self.metrics_comments_label)
        top_layout.addRow("成功/失败/跳过", self.metrics_outcome_label)
        top_layout.addRow("当前速度", self.metrics_speed_label)
        top_layout.addRow("当前阶段耗时", self.metrics_stage_elapsed_label)
        top_layout.addRow("总运行时长", self.metrics_total_elapsed_label)
        top_layout.addRow("残缺数据", self.discard_status_label)

        config_btn_row = QHBoxLayout()
        config_btn_row.addWidget(self.open_config_btn)
        config_btn_row.addWidget(self.choose_config_btn)
        config_btn_row.addWidget(self.reload_config_btn)
        config_btn_row.addStretch(1)

        control_btn_row = QHBoxLayout()
        control_btn_row.addWidget(self.start_btn)
        control_btn_row.addWidget(self.pause_btn)
        control_btn_row.addWidget(self.stop_btn)
        control_btn_row.addWidget(self.clear_log_btn)
        control_btn_row.addWidget(self.discard_failed_btn)
        control_btn_row.addStretch(1)

        path_box = QGroupBox("快捷入口")
        path_row = QHBoxLayout(path_box)
        path_row.addWidget(self.open_runtime_btn)
        path_row.addWidget(self.open_logs_btn)
        path_row.addWidget(self.open_state_btn)
        path_row.addWidget(self.open_bundle_btn)
        path_row.addStretch(1)

        config_center_box = QGroupBox("配置中心（Phase 3）")
        config_center_layout = QVBoxLayout(config_center_box)
        self.cfg_form = QFormLayout()
        self.cfg_form.addRow("名称", self.cfg_name_edit)
        self.cfg_form.addRow("", self.cfg_enabled_check)
        self.cfg_form.addRow("任务预设", self.cfg_preset_combo)
        self.cfg_form.addRow("账号 ID 列表", self.cfg_accounts_edit)
        self.cfg_form.addRow("采集时间范围", self.cfg_collect_lookback_combo)
        self.cfg_form.addRow("每关键词采集条数", self.cfg_max_notes_per_keyword_spin)
        self.cfg_form.addRow("关键词列表（关键词/问答模式）", self.cfg_keyword_list_edit)
        self.cfg_form.addRow("", self.cfg_keyword_tools_wrap)
        self.cfg_form.addRow("最低点赞量", self.cfg_min_like_spin)
        self.cfg_form.addRow("最低评论量", self.cfg_min_comment_spin)
        self.cfg_form.addRow("最低收藏量", self.cfg_min_collect_spin)
        self.cfg_form.addRow("最低转发量", self.cfg_min_share_spin)
        self.cfg_form.addRow("同问题最少回答数（问答模式）", self.cfg_min_answers_per_question_spin)
        config_center_layout.addLayout(self.cfg_form)

        cfg_btn_row = QHBoxLayout()
        cfg_btn_row.addWidget(self.cfg_validate_btn)
        cfg_btn_row.addWidget(self.cfg_save_btn)
        cfg_btn_row.addWidget(self.cfg_reset_btn)
        cfg_btn_row.addStretch(1)
        config_center_layout.addLayout(cfg_btn_row)

        profile_box = QGroupBox("当前配置摘要")
        profile_layout = QVBoxLayout(profile_box)
        profile_layout.addWidget(self.profile_detail)

        result_box = QGroupBox("结果浏览与导出（Phase 4）")
        result_layout = QVBoxLayout(result_box)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("结果类型"))
        filter_row.addWidget(self.result_type_combo)
        filter_row.addWidget(QLabel("关键词"))
        filter_row.addWidget(self.result_keyword_edit)
        filter_row.addWidget(QLabel("排序"))
        filter_row.addWidget(self.result_sort_combo)
        filter_row.addWidget(QLabel("时间范围"))
        filter_row.addWidget(self.result_recent_combo)
        filter_row.addWidget(self.result_refresh_btn)
        result_layout.addLayout(filter_row)
        result_layout.addWidget(self.result_list)
        result_layout.addWidget(QLabel("结果详情"))
        result_layout.addWidget(self.result_detail_edit)

        export_row = QHBoxLayout()
        export_row.addWidget(QLabel("导出目录"))
        export_row.addWidget(self.result_export_dir_edit)
        export_row.addWidget(self.result_choose_export_dir_btn)
        result_layout.addLayout(export_row)

        act_row = QHBoxLayout()
        act_row.addWidget(self.result_open_selected_btn)
        act_row.addWidget(self.result_open_parent_btn)
        act_row.addWidget(self.result_export_selected_btn)
        act_row.addWidget(self.result_export_filtered_btn)
        act_row.addStretch(1)
        result_layout.addLayout(act_row)

        history_box = QGroupBox("最近运行（最多 30 条）")
        history_layout = QVBoxLayout(history_box)
        history_layout.addWidget(self.history_list)
        history_layout.addWidget(QLabel("运行详情"))
        history_layout.addWidget(self.history_detail)

        stability_box = QGroupBox("稳定性与守护运行（Phase 5）")
        stability_layout = QVBoxLayout(stability_box)
        svc_row_1 = QHBoxLayout()
        svc_row_1.addWidget(self.svc_install_btn)
        svc_row_1.addWidget(self.svc_uninstall_btn)
        svc_row_1.addWidget(self.svc_status_btn)
        svc_row_1.addStretch(1)
        stability_layout.addLayout(svc_row_1)

        svc_row_2 = QHBoxLayout()
        svc_row_2.addWidget(self.svc_start_btn)
        svc_row_2.addWidget(self.svc_stop_btn)
        svc_row_2.addWidget(self.svc_restart_btn)
        svc_row_2.addWidget(self.health_check_btn)
        svc_row_2.addWidget(self.health_script_btn)
        svc_row_2.addStretch(1)
        stability_layout.addLayout(svc_row_2)
        stability_layout.addWidget(self.stability_output_edit)

        log_box = QGroupBox("实时日志")
        log_layout = QVBoxLayout(log_box)
        log_layout.addWidget(self.log_edit)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(config_center_box, 5)
        right_layout.addWidget(profile_box, 2)
        right_layout.addWidget(result_box, 6)
        right_layout.addWidget(history_box, 4)
        right_layout.addWidget(stability_box, 4)

        splitter = QSplitter(Qt.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(log_box)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 6)
        splitter.setStretchFactor(1, 7)

        main = QVBoxLayout(root)
        main.addWidget(top_box)
        main.addLayout(config_btn_row)
        main.addLayout(control_btn_row)
        main.addWidget(path_box)
        main.addWidget(splitter, 1)

    def _bind_events(self) -> None:
        self.profile_combo.currentIndexChanged.connect(self._on_profile_changed)

        self.start_btn.clicked.connect(self._start_selected_profile)
        self.pause_btn.clicked.connect(self._toggle_pause_current_process)
        self.stop_btn.clicked.connect(self._stop_current_process)
        self.clear_log_btn.clicked.connect(self.log_edit.clear)
        self.discard_failed_btn.clicked.connect(self._discard_failed_run_data)

        self.open_config_btn.clicked.connect(self._open_config_file)
        self.choose_config_btn.clicked.connect(self._choose_config_file)
        self.reload_config_btn.clicked.connect(self._reload_config_from_file)

        self.open_runtime_btn.clicked.connect(lambda: self._open_dir(self.app_cfg.workspace.runtime_root))
        self.open_logs_btn.clicked.connect(lambda: self._open_dir(self.logs_dir))
        self.open_state_btn.clicked.connect(lambda: self._open_dir(self.app_cfg.workspace.state_root))
        self.open_bundle_btn.clicked.connect(lambda: self._open_dir(self.app_cfg.workspace.bundle_root))

        self.cfg_preset_combo.currentIndexChanged.connect(self._update_mode_sensitive_fields)
        self.cfg_keywords_from_clipboard_btn.clicked.connect(self._import_keywords_from_clipboard)
        self.cfg_keywords_from_file_btn.clicked.connect(self._import_keywords_from_file)
        self.cfg_validate_btn.clicked.connect(self._validate_form_action)
        self.cfg_save_btn.clicked.connect(self._save_form_action)
        self.cfg_reset_btn.clicked.connect(self._reset_form_action)

        self.result_refresh_btn.clicked.connect(self._refresh_results)
        self.result_type_combo.currentIndexChanged.connect(self._refresh_results)
        self.result_sort_combo.currentIndexChanged.connect(self._refresh_results)
        self.result_recent_combo.currentIndexChanged.connect(self._refresh_results)
        self.result_keyword_edit.textChanged.connect(self._refresh_results)
        self.result_list.currentRowChanged.connect(self._on_result_selected)
        self.result_choose_export_dir_btn.clicked.connect(self._choose_export_dir)
        self.result_open_selected_btn.clicked.connect(self._open_selected_result)
        self.result_open_parent_btn.clicked.connect(self._open_selected_parent)
        self.result_export_selected_btn.clicked.connect(self._export_selected_results)
        self.result_export_filtered_btn.clicked.connect(self._export_filtered_results)

        self.svc_install_btn.clicked.connect(self._install_service)
        self.svc_uninstall_btn.clicked.connect(self._uninstall_service)
        self.svc_status_btn.clicked.connect(self._query_service_status)
        self.svc_start_btn.clicked.connect(lambda: self._run_systemctl_action("start"))
        self.svc_stop_btn.clicked.connect(lambda: self._run_systemctl_action("stop"))
        self.svc_restart_btn.clicked.connect(lambda: self._run_systemctl_action("restart"))
        self.health_check_btn.clicked.connect(lambda: self._run_health_check(log_to_panel=True))
        self.health_script_btn.clicked.connect(self._run_collect_status_script)

        self.history_list.currentRowChanged.connect(self._on_history_selected)

    def _on_profile_changed(self) -> None:
        self._load_form_from_selected_profile()
        self._load_profile_summary()

    def _set_status_display(self, status_text: str, status_style: str, notify: bool = False) -> None:
        self.status_label.setText(f"状态：{status_text}")
        self.status_label.setStyleSheet(STATUS_STYLE.get(status_style, STATUS_STYLE["idle"]))
        if notify:
            self.statusBar().showMessage(f"任务状态：{status_text}", 3500)

    def _set_running_ui(
        self,
        running: bool,
        status_override: Optional[str] = None,
        status_style: Optional[str] = None,
        update_status: bool = True,
        notify_status: bool = False,
    ) -> None:
        self.start_btn.setEnabled(not running)
        pause_enabled = running and (status_style != "retry")
        self.pause_btn.setEnabled(pause_enabled)
        if not running:
            self.pause_btn.setText("暂停任务")
            self.is_paused = False
        self.stop_btn.setEnabled(running)
        self.profile_combo.setEnabled(not running)
        self.discard_failed_btn.setEnabled((not running) and (self.discard_snapshot_dir is not None))
        for widget in self._config_widgets:
            widget.setEnabled(not running)
        if update_status:
            status_text = status_override if status_override else STATUS_CN["running" if running else "idle"]
            style_key = status_style if status_style else ("running" if running else "idle")
            self._set_status_display(status_text, style_key, notify=notify_status)

    def _ensure_editable_when_idle(self) -> None:
        running = self.current_process is not None and self.current_process.state() != QProcess.NotRunning
        retry_waiting = self.pending_retry_timer is not None and self.pending_retry_timer.isActive()
        if running or retry_waiting:
            return

        # Explicitly recover from occasional stale disabled widgets.
        self.profile_combo.setEnabled(True)
        for widget in self._config_widgets:
            if not widget.isEnabled():
                widget.setEnabled(True)
        self.cfg_name_edit.setReadOnly(False)
        self.cfg_accounts_edit.setReadOnly(False)
        self.cfg_keyword_list_edit.setReadOnly(False)

    def _append_log(self, text: str) -> None:
        if not text:
            return
        for line in text.splitlines():
            ts = dt.datetime.now().strftime("%H:%M:%S")
            self.log_edit.appendPlainText(f"[{ts}] {line}")
        sb = self.log_edit.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _reset_run_metrics(self) -> None:
        self.run_started_monotonic = 0.0
        self.stage_started_monotonic = 0.0
        self.metrics_baseline_notes = 0
        self.metrics_baseline_comments = 0
        self.metrics_notes = 0
        self.metrics_comments = 0
        self.metrics_last_total = 0
        self.metrics_last_sample_ts = 0.0
        self.metrics_speed_per_min = 0.0
        self.metrics_success_count = 0
        self.metrics_failed_count = 0
        self.metrics_skipped_count = 0
        self.stage_terminal_status_map = {}
        self._refresh_metrics_labels()
        self._refresh_elapsed_labels_tick()

    def _refresh_metrics_labels(self) -> None:
        self.metrics_notes_label.setText(f"{self.metrics_notes} 条")
        self.metrics_comments_label.setText(f"{self.metrics_comments} 条")
        self.metrics_outcome_label.setText(
            f"成功 {self.metrics_success_count} / 失败 {self.metrics_failed_count} / 跳过 {self.metrics_skipped_count}"
        )
        self.metrics_speed_label.setText(f"{self.metrics_speed_per_min:.1f} 条/分钟")

    def _start_metric_timers(self) -> None:
        if not self.elapsed_timer.isActive():
            self.elapsed_timer.start()
        if not self.metrics_timer.isActive():
            self.metrics_timer.start()

    def _stop_metric_timers(self) -> None:
        if self.elapsed_timer.isActive():
            self.elapsed_timer.stop()
        if self.metrics_timer.isActive():
            self.metrics_timer.stop()

    def _refresh_elapsed_labels_tick(self) -> None:
        now = time.monotonic()
        stage_elapsed = 0.0
        total_elapsed = 0.0
        if self.stage_started_monotonic > 0:
            stage_elapsed = max(0.0, now - self.stage_started_monotonic)
        if self.run_started_monotonic > 0:
            total_elapsed = max(0.0, now - self.run_started_monotonic)
        self.metrics_stage_elapsed_label.setText(_format_duration_mmss(stage_elapsed))
        self.metrics_total_elapsed_label.setText(_format_duration_mmss(total_elapsed))

    def _count_key_occurrences_in_json(self, path: Path, key: str) -> int:
        needle = f'"{key}"'
        total = 0
        try:
            with path.open("r", encoding="utf-8", errors="replace") as f:
                while True:
                    chunk = f.read(1024 * 512)
                    if not chunk:
                        break
                    total += chunk.count(needle)
            if total > 0:
                return total
        except Exception:
            pass

        try:
            payload = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            return 0
        if isinstance(payload, list):
            return sum(1 for item in payload if isinstance(item, dict) and key in item)
        if isinstance(payload, dict):
            return 1 if key in payload else 0
        return 0

    def _collect_runtime_item_counts(self) -> Tuple[int, int]:
        raw_root = self.app_cfg.workspace.runtime_root / "data" / "raw"
        if not raw_root.exists():
            return 0, 0

        notes = 0
        comments = 0
        try:
            for path in raw_root.rglob("*.json"):
                if not path.is_file():
                    continue
                name = path.name.lower()
                if "_contents_" in name:
                    file_notes = self._count_key_occurrences_in_json(path, "content_id")
                    if file_notes <= 0:
                        file_notes = self._count_key_occurrences_in_json(path, "note_id")
                    notes += file_notes
                elif "_comments_" in name:
                    comments += self._count_key_occurrences_in_json(path, "comment_id")
        except Exception:
            return notes, comments
        return notes, comments

    def _refresh_run_metrics_tick(self, force: bool = False) -> None:
        running = self.current_process is not None and self.current_process.state() != QProcess.NotRunning
        retry_waiting = self.pending_retry_timer is not None and self.pending_retry_timer.isActive()
        if not force and not running and not retry_waiting:
            return

        now = time.monotonic()
        total_notes, total_comments = self._collect_runtime_item_counts()
        self.metrics_notes = max(0, total_notes - self.metrics_baseline_notes)
        self.metrics_comments = max(0, total_comments - self.metrics_baseline_comments)
        total_items = self.metrics_notes + self.metrics_comments

        if self.metrics_last_sample_ts > 0:
            dt_sec = now - self.metrics_last_sample_ts
            delta = total_items - self.metrics_last_total
            if dt_sec > 0 and delta >= 0:
                instant_speed = (float(delta) / dt_sec) * 60.0
                if self.metrics_speed_per_min <= 0:
                    self.metrics_speed_per_min = instant_speed
                else:
                    self.metrics_speed_per_min = (self.metrics_speed_per_min * 0.6) + (instant_speed * 0.4)

        self.metrics_last_sample_ts = now
        self.metrics_last_total = total_items
        self._refresh_metrics_labels()
        self._refresh_elapsed_labels_tick()

    def _apply_stage_terminal_counter(self, stage_key: str, stage_status: str) -> None:
        if not stage_key or stage_key == "completed":
            return
        if stage_status not in {"success", "failed", "skipped"}:
            return
        previous = self.stage_terminal_status_map.get(stage_key)
        if previous == stage_status:
            return

        if previous == "success":
            self.metrics_success_count = max(0, self.metrics_success_count - 1)
        elif previous == "failed":
            self.metrics_failed_count = max(0, self.metrics_failed_count - 1)
        elif previous == "skipped":
            self.metrics_skipped_count = max(0, self.metrics_skipped_count - 1)

        self.stage_terminal_status_map[stage_key] = stage_status
        if stage_status == "success":
            self.metrics_success_count += 1
        elif stage_status == "failed":
            self.metrics_failed_count += 1
        elif stage_status == "skipped":
            self.metrics_skipped_count += 1
        self._refresh_metrics_labels()

    def _snapshot_root(self) -> Path:
        root = self.app_cfg.workspace.state_root / "run_snapshots"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _update_discard_status_ui(self) -> None:
        running = self.current_process is not None and self.current_process.state() != QProcess.NotRunning
        if self.discard_snapshot_dir is None:
            self.discard_status_label.setText("无可丢弃残缺数据")
            self.discard_status_label.setStyleSheet("color: #a7b1bd;")
            self.discard_failed_btn.setEnabled(False)
            return
        status_cn = STATUS_CN.get(self.discard_snapshot_status, self.discard_snapshot_status or "失败")
        self.discard_status_label.setText(f"可丢弃：{self.discard_snapshot_run_id}（{status_cn}）")
        self.discard_status_label.setStyleSheet("color: #ffb84d; font-weight: 700;")
        self.discard_failed_btn.setEnabled(not running)

    def _clear_discard_candidate(self, remove_snapshot: bool = False) -> None:
        snapshot_dir = self.discard_snapshot_dir
        self.discard_snapshot_dir = None
        self.discard_snapshot_run_id = ""
        self.discard_snapshot_status = ""
        if remove_snapshot and snapshot_dir and snapshot_dir.exists():
            try:
                shutil.rmtree(snapshot_dir)
            except Exception as exc:
                self._append_log(f"[残缺数据] 清理快照目录失败：{exc}")
        self._update_discard_status_ui()

    def _register_discard_candidate(self, run_id: str, status: str, snapshot_dir: Optional[Path]) -> None:
        if snapshot_dir is None or not snapshot_dir.exists():
            return
        self.discard_snapshot_dir = snapshot_dir
        self.discard_snapshot_run_id = run_id
        self.discard_snapshot_status = status
        self._append_log(f"[残缺数据] 已保留本次快照，可执行“丢弃本次已下载数据”：{run_id}")
        self._update_discard_status_ui()

    def _prepare_task_snapshot(self) -> None:
        if self.current_task_snapshot_dir is not None:
            return
        raw_root = self.app_cfg.workspace.runtime_root / "data" / "raw"
        if not raw_root.exists():
            self._append_log(f"[快照] raw 目录不存在，跳过：{raw_root}")
            return

        snapshot_dir = self._snapshot_root() / self.current_run_id
        backup_root = snapshot_dir / "json_backup"
        meta_path = snapshot_dir / "snapshot_meta.json"
        backup_relpaths: List[str] = []
        try:
            for src in raw_root.rglob("*.json"):
                if not src.is_file():
                    continue
                rel = src.relative_to(raw_root)
                dst = backup_root / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                backup_relpaths.append(str(rel))

            meta: Dict[str, Any] = {
                "schema_version": "1.0.0",
                "run_id": self.current_run_id,
                "started_at": self.current_started_at,
                "raw_root": str(raw_root),
                "backup_json_relpaths": backup_relpaths,
            }
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")

            self.current_task_snapshot_dir = snapshot_dir
            self.current_task_snapshot_meta = meta_path
            self.current_task_snapshot_started_at = self.current_started_at
            self._append_log(f"[快照] 已创建任务快照：{len(backup_relpaths)} 个 JSON 文件")
        except Exception as exc:
            self._append_log(f"[快照] 创建失败，已跳过：{exc}")
            self.current_task_snapshot_dir = None
            self.current_task_snapshot_meta = None
            self.current_task_snapshot_started_at = ""
            try:
                if snapshot_dir.exists():
                    shutil.rmtree(snapshot_dir)
            except Exception:
                pass

    def _drop_current_task_snapshot(self, remove_snapshot: bool) -> None:
        snapshot_dir = self.current_task_snapshot_dir
        self.current_task_snapshot_dir = None
        self.current_task_snapshot_meta = None
        self.current_task_snapshot_started_at = ""
        if remove_snapshot and snapshot_dir and snapshot_dir.exists():
            try:
                shutil.rmtree(snapshot_dir)
            except Exception as exc:
                self._append_log(f"[快照] 清理快照目录失败：{exc}")

    def _discard_failed_run_data(self) -> None:
        if self.current_process and self.current_process.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "操作受限", "任务运行中，暂不能执行丢弃。")
            return
        snapshot_dir = self.discard_snapshot_dir
        if snapshot_dir is None or not snapshot_dir.exists():
            QMessageBox.information(self, "无可丢弃数据", "当前没有可丢弃的残缺数据。")
            self._clear_discard_candidate(remove_snapshot=False)
            return

        status_cn = STATUS_CN.get(self.discard_snapshot_status, self.discard_snapshot_status or "失败")
        msg = (
            f"将回滚本次失败任务（{self.discard_snapshot_run_id}，{status_cn}）对 raw 数据目录的改动。\n"
            "会删除本次新增下载文件，并恢复本次运行前的 JSON。\n\n"
            "确认继续吗？"
        )
        answer = QMessageBox.question(self, "确认丢弃本次下载", msg, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return

        ok, detail = self._rollback_raw_data_from_snapshot(snapshot_dir)
        if not ok:
            QMessageBox.critical(self, "丢弃失败", detail)
            self._append_log(f"[残缺数据] 丢弃失败：{detail}")
            return

        self._append_log(f"[残缺数据] {detail}")
        self._clear_discard_candidate(remove_snapshot=True)
        self._refresh_results()
        QMessageBox.information(self, "丢弃完成", detail)

    def _rollback_raw_data_from_snapshot(self, snapshot_dir: Path) -> Tuple[bool, str]:
        meta_path = snapshot_dir / "snapshot_meta.json"
        if not meta_path.exists():
            return False, f"快照元数据不存在：{meta_path}"
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception as exc:
            return False, f"读取快照元数据失败：{exc}"

        raw_root = Path(str(meta.get("raw_root", "")).strip())
        if not raw_root.exists():
            return False, f"raw 目录不存在：{raw_root}"
        backup_relpaths = meta.get("backup_json_relpaths", [])
        if not isinstance(backup_relpaths, list):
            backup_relpaths = []
        backup_set = {str(x) for x in backup_relpaths if str(x).strip()}
        backup_root = snapshot_dir / "json_backup"

        started_at = str(meta.get("started_at", "")).strip()
        start_ts = 0.0
        if started_at:
            try:
                start_ts = dt.datetime.fromisoformat(started_at).timestamp()
            except Exception:
                start_ts = 0.0

        restored_json = 0
        removed_json = 0
        removed_media = 0

        try:
            for rel_text in sorted(backup_set):
                backup_file = backup_root / rel_text
                if not backup_file.exists():
                    continue
                dst = raw_root / rel_text
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(backup_file, dst)
                restored_json += 1

            for path in raw_root.rglob("*.json"):
                if not path.is_file():
                    continue
                rel = str(path.relative_to(raw_root))
                if rel in backup_set:
                    continue
                try:
                    path.unlink()
                    removed_json += 1
                except Exception:
                    continue

            if start_ts > 0:
                for path in raw_root.rglob("*"):
                    if not path.is_file():
                        continue
                    if path.suffix.lower() == ".json":
                        continue
                    try:
                        if path.stat().st_mtime >= start_ts:
                            path.unlink()
                            removed_media += 1
                    except Exception:
                        continue

            for d in sorted([p for p in raw_root.rglob("*") if p.is_dir()], key=lambda x: len(x.parts), reverse=True):
                try:
                    d.rmdir()
                except OSError:
                    continue
        except Exception as exc:
            return False, f"回滚 raw 数据失败：{exc}"

        return (
            True,
            f"已回滚完成：恢复 JSON {restored_json} 个，删除新增 JSON {removed_json} 个，删除本次新增媒体文件 {removed_media} 个。",
        )

    def _reset_stage_progress(self) -> None:
        self.current_stage_key = ""
        self.last_non_terminal_progress = 0
        self.stage_started_monotonic = 0.0
        self.stage_progress.setValue(0)
        self.stage_label.setText("当前阶段：待开始")
        self.stage_label.setStyleSheet(STAGE_STYLE["skipped"])
        self.stage_detail_label.setText("阶段详情：等待任务启动")
        self._refresh_elapsed_labels_tick()

    def _update_stage_progress(self, stage: str, status: str, progress: int, text: str) -> None:
        stage_key = str(stage or "").strip()
        stage_status = str(status or "running").strip().lower()
        stage_text = str(text or "").strip() or stage_key or "进行中"
        pct = max(0, min(100, int(progress)))
        status_cn = STAGE_STATUS_CN.get(stage_status, stage_status)

        previous_stage_key = self.current_stage_key
        if stage_key and stage_key != previous_stage_key:
            self.stage_started_monotonic = time.monotonic()
        if stage_key:
            self.current_stage_key = stage_key
        if stage_key != "completed":
            self.last_non_terminal_progress = pct
        self._apply_stage_terminal_counter(stage_key, stage_status)
        self.stage_progress.setValue(pct)
        self.stage_label.setText(f"当前阶段：{stage_text}")
        self.stage_label.setStyleSheet(STAGE_STYLE.get(stage_status, STAGE_STYLE["running"]))
        self.stage_detail_label.setText(f"阶段详情：{status_cn}（{pct}%）")
        self._refresh_elapsed_labels_tick()

    def _parse_stage_event_line(self, line: str) -> bool:
        if "[STAGE]" not in line:
            return False
        match = re.search(r"\[STAGE\]\s*(.+)$", line)
        if not match:
            return False
        payload = match.group(1).strip()
        parts = payload.split("|", 3)
        if len(parts) != 4:
            return False
        stage, status, pct_text, text = parts
        stage_key = str(stage or "").strip().lower()
        # Final status is driven by process exit in _complete_current_attempt.
        # Ignore external completed events to prevent failed runs from being shown as 100%.
        if stage_key == "completed":
            return True
        try:
            pct = int(str(pct_text).strip())
        except Exception:
            return False
        self._update_stage_progress(stage=stage, status=status, progress=pct, text=text)
        return True

    def _append_stability(self, text: str) -> None:
        if not text:
            return
        ts = dt.datetime.now().strftime("%H:%M:%S")
        self.stability_output_edit.appendPlainText(f"[{ts}] {text}")
        sb = self.stability_output_edit.verticalScrollBar()
        sb.setValue(sb.maximum())

    def _write_log_file(self, text: str) -> None:
        if not text or self.current_log_path is None:
            return
        self.current_log_path.parent.mkdir(parents=True, exist_ok=True)
        with self.current_log_path.open("a", encoding="utf-8") as fw:
            fw.write(text)

    def _open_dir(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_config_file(self) -> None:
        if not self.config_path.exists():
            QMessageBox.warning(self, "文件不存在", f"配置文件不存在：\n{self.config_path}")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.config_path)))

    def _update_config_label(self) -> None:
        display = _elide_middle(str(self.config_path), max_len=140)
        self.config_label.setText(display)
        self.config_label.setToolTip(str(self.config_path))

    def _sync_profile_combo_items(self, selected_profile_id: str | None = None) -> None:
        if selected_profile_id is None and self.profile_combo.count() > 0:
            selected_profile_id = str(self.profile_combo.currentData())
        self.profile_combo.blockSignals(True)
        self.profile_combo.clear()
        for p in self.profiles:
            status_text = "启用" if p.enabled else "禁用"
            preset_text = PRESET_CN.get(p.pipeline.preset, p.pipeline.preset)
            self.profile_combo.addItem(f"{p.name}（{status_text} | {preset_text}）", p.profile_id)
        if selected_profile_id:
            idx = self.profile_combo.findData(selected_profile_id)
            if idx >= 0:
                self.profile_combo.setCurrentIndex(idx)
        self.profile_combo.blockSignals(False)

    def _selected_profile_index(self) -> int:
        profile_id = self.profile_combo.currentData()
        for idx, p in enumerate(self.profiles):
            if p.profile_id == profile_id:
                return idx
        raise RuntimeError(f"找不到选中的 profile: {profile_id}")

    def _selected_profile(self) -> ProfileConfig:
        return self.profiles[self._selected_profile_index()]

    def _set_config_form_field_visible(self, field: QWidget, visible: bool) -> None:
        label = self.cfg_form.labelForField(field)
        if label is not None:
            label.setVisible(visible)
        field.setVisible(visible)

    def _update_mode_sensitive_fields(self) -> None:
        preset = str(self.cfg_preset_combo.currentData() or "")
        show_accounts = preset in {"single_account", "keyword_threshold", "question_answer"}
        show_keyword = preset in {"keyword_threshold", "question_answer"}
        show_qa_only = preset == "question_answer"

        self._set_config_form_field_visible(self.cfg_accounts_edit, show_accounts)
        for widget in [
            self.cfg_keyword_list_edit,
            self.cfg_keyword_tools_wrap,
            self.cfg_min_like_spin,
            self.cfg_min_comment_spin,
            self.cfg_min_collect_spin,
            self.cfg_min_share_spin,
        ]:
            self._set_config_form_field_visible(widget, show_keyword)
        self._set_config_form_field_visible(self.cfg_min_answers_per_question_spin, show_qa_only)

    def _import_keywords_from_clipboard(self) -> None:
        clipboard = QGuiApplication.clipboard()
        text = clipboard.text() if clipboard is not None else ""
        items = _parse_items(text)
        if not items:
            QMessageBox.information(self, "无可导入关键词", "剪贴板中未检测到关键词内容。")
            return
        self.cfg_keyword_list_edit.setPlainText("\n".join(items))
        self.statusBar().showMessage(f"已从剪贴板导入 {len(items)} 个关键词", 3000)

    def _import_keywords_from_file(self) -> None:
        path_text, _ = QFileDialog.getOpenFileName(
            self,
            "导入关键词文件",
            str(self.config_path.parent),
            "文本/JSON 文件 (*.txt *.csv *.json);;所有文件 (*)",
        )
        if not path_text:
            return

        path = Path(path_text)
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except Exception as exc:
            QMessageBox.warning(self, "读取失败", f"无法读取文件：\n{path}\n\n{exc}")
            return

        items: List[str] = []
        if path.suffix.lower() == ".json":
            try:
                payload = json.loads(raw)
                if isinstance(payload, list):
                    items = [str(v).strip() for v in payload if str(v).strip()]
                elif isinstance(payload, dict):
                    keywords = payload.get("keywords")
                    if isinstance(keywords, list):
                        items = [str(v).strip() for v in keywords if str(v).strip()]
            except Exception:
                items = []

        if not items:
            items = _parse_items(raw)
        if not items:
            QMessageBox.information(self, "无可导入关键词", "文件中未解析到关键词。")
            return

        items = _parse_items("\n".join(items))
        self.cfg_keyword_list_edit.setPlainText("\n".join(items))
        self.statusBar().showMessage(f"已从文件导入 {len(items)} 个关键词", 3000)

    def _load_form_from_selected_profile(self) -> None:
        p = self._selected_profile()

        self.cfg_name_edit.setText(p.name)
        self.cfg_enabled_check.setChecked(p.enabled)

        self.cfg_preset_combo.blockSignals(True)
        idx = self.cfg_preset_combo.findData(p.pipeline.preset)
        if idx >= 0:
            self.cfg_preset_combo.setCurrentIndex(idx)
        self.cfg_preset_combo.blockSignals(False)

        self.cfg_accounts_edit.setText(", ".join(p.account_ids))

        lookback_idx = self.cfg_collect_lookback_combo.findData(int(p.execution.lookback_days))
        if lookback_idx < 0:
            label = f"最近 {int(p.execution.lookback_days)} 天"
            self.cfg_collect_lookback_combo.addItem(label, int(p.execution.lookback_days))
            lookback_idx = self.cfg_collect_lookback_combo.findData(int(p.execution.lookback_days))
        if lookback_idx >= 0:
            self.cfg_collect_lookback_combo.setCurrentIndex(lookback_idx)
        self.cfg_max_notes_per_keyword_spin.setValue(int(p.execution.max_notes_per_keyword))

        kw = p.pipeline.keyword_target
        self.cfg_keyword_list_edit.setPlainText("\n".join(kw.keywords))
        self.cfg_min_like_spin.setValue(int(kw.min_like_count))
        self.cfg_min_comment_spin.setValue(int(kw.min_comment_count))
        self.cfg_min_collect_spin.setValue(int(kw.min_collect_count))
        self.cfg_min_share_spin.setValue(int(kw.min_share_count))
        self.cfg_min_answers_per_question_spin.setValue(int(kw.min_answers_per_question))

        self._update_mode_sensitive_fields()

    def _validate_form(self) -> ProfileConfig:
        old = self._selected_profile()

        name = self.cfg_name_edit.text().strip()
        if not name:
            raise ValueError("名称不能为空")

        preset = str(self.cfg_preset_combo.currentData() or "").strip()
        if preset not in {"single_account", "keyword_threshold", "question_answer"}:
            raise ValueError(f"任务预设非法: {preset}")

        lookback_days = int(self.cfg_collect_lookback_combo.currentData() or old.execution.lookback_days)
        if lookback_days < 1 or lookback_days > 3650:
            raise ValueError("采集时间范围必须在 1~3650 天")
        max_notes_per_keyword = int(self.cfg_max_notes_per_keyword_spin.value())
        if max_notes_per_keyword < 20 or max_notes_per_keyword > 10000:
            raise ValueError("每关键词采集条数必须在 20~10000")

        account_ids = _parse_items(self.cfg_accounts_edit.text())
        keywords = _parse_items(self.cfg_keyword_list_edit.toPlainText())

        if preset == "single_account" and len(account_ids) != 1:
            raise ValueError("单账号模式必须且仅能设置 1 个账号 ID")

        if preset == "keyword_threshold":
            if len(account_ids) > 1:
                raise ValueError("关键词模式最多设置 1 个账号 ID（可为空）")
            if not keywords:
                raise ValueError("关键词模式至少需要 1 个关键词")
        if preset == "question_answer":
            if len(account_ids) > 1:
                raise ValueError("问题-回答模式最多设置 1 个账号 ID（可为空）")
            if not keywords:
                raise ValueError("问题-回答模式至少需要 1 个关键词")

        keyword_target = KeywordTargetConfig(
            keywords=keywords,
            min_like_count=int(self.cfg_min_like_spin.value()),
            min_comment_count=int(self.cfg_min_comment_spin.value()),
            min_collect_count=int(self.cfg_min_collect_spin.value()),
            min_share_count=int(self.cfg_min_share_spin.value()),
            min_answers_per_question=int(self.cfg_min_answers_per_question_spin.value()),
        )

        pipeline = PipelineConfig(
            preset=preset,
            source_platform=old.pipeline.source_platform,
            enable_comment_collection=old.pipeline.enable_comment_collection,
            enable_transcript=old.pipeline.enable_transcript,
            enable_writer_dataset=old.pipeline.enable_writer_dataset,
            keyword_target=keyword_target,
        )

        execution = ExecutionConfig(
            allow_parallel_runs=old.execution.allow_parallel_runs,
            stop_timeout_sec=old.execution.stop_timeout_sec,
            lookback_days=lookback_days,
            max_notes_per_keyword=max_notes_per_keyword,
            env_overrides=dict(old.execution.env_overrides),
            extra_args=list(old.execution.extra_args),
            retry_enabled=old.execution.retry_enabled,
            max_retries=old.execution.max_retries,
            retry_delay_sec=old.execution.retry_delay_sec,
        )

        return ProfileConfig(
            profile_id=old.profile_id,
            name=name,
            enabled=self.cfg_enabled_check.isChecked(),
            account_ids=account_ids,
            pipeline=pipeline,
            execution=execution,
        )

    def _apply_profile_update(self, updated: ProfileConfig) -> None:
        target_idx = -1
        for idx, p in enumerate(self.profiles):
            if p.profile_id == updated.profile_id:
                target_idx = idx
                break
        if target_idx < 0:
            raise RuntimeError(f"找不到 profile: {updated.profile_id}")

        self.profiles[target_idx] = updated
        self.app_cfg = AppConfig(
            schema_version=self.app_cfg.schema_version,
            workspace=self.app_cfg.workspace,
            profiles=list(self.profiles),
        )
        save_app_config(self.app_cfg, self.config_path)

        self._sync_profile_combo_items(selected_profile_id=updated.profile_id)
        self._load_form_from_selected_profile()
        self._load_profile_summary()

    def _validate_form_action(self) -> None:
        try:
            updated = self._validate_form()
            preset_text = PRESET_CN.get(updated.pipeline.preset, updated.pipeline.preset)
            QMessageBox.information(self, "校验通过", f"配置合法：{updated.name} / {preset_text}")
        except Exception as exc:
            QMessageBox.critical(self, "校验失败", str(exc))

    def _save_form_action(self) -> None:
        if self.current_process and self.current_process.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "保存受限", "任务运行中，不能保存配置。请先停止任务。")
            return
        if self.pending_retry_timer and self.pending_retry_timer.isActive():
            QMessageBox.warning(self, "保存受限", "当前处于重试等待中，不能保存配置。请先停止任务。")
            return

        try:
            updated = self._validate_form()
            self._apply_profile_update(updated)
            self._append_log(f"[配置] 已保存 profile: {updated.profile_id} ({updated.name})")
            self.statusBar().showMessage("配置已保存并应用", 3000)
            QMessageBox.information(self, "保存成功", "配置已保存并应用到配置文件")
        except Exception as exc:
            QMessageBox.critical(self, "保存失败", str(exc))

    def _reset_form_action(self) -> None:
        self._load_form_from_selected_profile()
        self._load_profile_summary()
        self.statusBar().showMessage("已放弃修改并重载当前配置", 2500)

    def _load_profile_summary(self) -> None:
        try:
            p = self._selected_profile()
        except Exception:
            self.profile_detail.setPlainText("未选中配置")
            return

        lines: List[str] = []
        lines.append(f"名称: {p.name}")
        lines.append(f"ID: {p.profile_id}")
        lines.append(f"模式: {PRESET_CN.get(p.pipeline.preset, p.pipeline.preset)}")
        lines.append(f"启用: {'是' if p.enabled else '否'}")
        lines.append(f"来源平台: {p.pipeline.source_platform}")
        lines.append(f"采集时间范围: 最近 {p.execution.lookback_days} 天")
        lines.append(f"每关键词采集条数: {p.execution.max_notes_per_keyword}")
        lines.append(f"账号ID: {', '.join(p.account_ids) if p.account_ids else '全部账号（由底层配置决定）'}")
        lines.append(f"评论采集: {'开' if p.pipeline.enable_comment_collection else '关'}")
        lines.append(f"转写: {'开' if p.pipeline.enable_transcript else '关'}")
        lines.append(f"素材整理: {'开' if p.pipeline.enable_writer_dataset else '关'}")
        lines.append(f"失败自动重试: {'开' if p.execution.retry_enabled else '关'}")
        lines.append(f"最大重试次数: {p.execution.max_retries}")
        lines.append(f"重试间隔: {p.execution.retry_delay_sec} 秒")

        if p.pipeline.preset in {"keyword_threshold", "question_answer"}:
            kw = p.pipeline.keyword_target
            lines.append("")
            lines.append("关键词阈值:")
            lines.append(f"- 关键词: {', '.join(kw.keywords) if kw.keywords else '(空)'}")
            lines.append(f"- 最低点赞: {kw.min_like_count}")
            lines.append(f"- 最低评论: {kw.min_comment_count}")
            lines.append(f"- 最低收藏: {kw.min_collect_count}")
            lines.append(f"- 最低转发: {kw.min_share_count}")
            if p.pipeline.preset == "question_answer":
                lines.append(f"- 同问题最少回答数: {kw.min_answers_per_question}")

        self.profile_detail.setPlainText("\n".join(lines))

    def _load_config_from_path(self, new_path: Path, selected_profile_id: str | None = None) -> None:
        self._drop_current_task_snapshot(remove_snapshot=False)
        self._clear_discard_candidate(remove_snapshot=False)

        loaded = load_app_config(new_path)
        self.config_path = new_path
        self.app_cfg = loaded
        self.profiles = list(loaded.profiles)
        if not self.profiles:
            raise ConfigError("配置中没有可用 profile")

        self.history_path = self.app_cfg.workspace.state_root / "run_history.json"
        self.logs_dir = self.app_cfg.workspace.state_root / "logs"
        self.logs_dir.mkdir(parents=True, exist_ok=True)

        self.result_export_dir_edit.setText(str(self.app_cfg.workspace.state_root / "exports"))

        self._sync_profile_combo_items(selected_profile_id=selected_profile_id)
        self._update_config_label()
        self._load_form_from_selected_profile()
        self._load_profile_summary()
        self._reload_history()
        self._refresh_results()
        self._run_health_check(log_to_panel=False)

    def _choose_config_file(self) -> None:
        if self.current_process and self.current_process.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "操作受限", "任务运行中，不能切换配置文件。")
            return
        if self.pending_retry_timer and self.pending_retry_timer.isActive():
            QMessageBox.warning(self, "操作受限", "当前处于重试等待中，不能切换配置文件。")
            return

        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择配置文件",
            str(self.config_path.parent),
            "JSON 文件 (*.json);;所有文件 (*)",
        )
        if not selected:
            return

        selected_profile_id = str(self.profile_combo.currentData() or "")
        try:
            self._load_config_from_path(Path(selected).expanduser().resolve(), selected_profile_id=selected_profile_id)
            self.statusBar().showMessage("配置文件已切换", 3000)
            self._append_log(f"[配置] 已切换配置文件: {selected}")
        except Exception as exc:
            QMessageBox.critical(self, "切换配置失败", str(exc))

    def _reload_config_from_file(self) -> None:
        if self.current_process and self.current_process.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "操作受限", "任务运行中，不能重载配置文件。")
            return
        if self.pending_retry_timer and self.pending_retry_timer.isActive():
            QMessageBox.warning(self, "操作受限", "当前处于重试等待中，不能重载配置文件。")
            return
        selected_profile_id = str(self.profile_combo.currentData() or "")
        try:
            self._load_config_from_path(self.config_path, selected_profile_id=selected_profile_id)
            self.statusBar().showMessage("配置已重载", 2500)
            self._append_log("[配置] 已重新加载当前配置文件")
        except Exception as exc:
            QMessageBox.critical(self, "重载配置失败", str(exc))

    def _detect_conflicting_background_runs(self) -> List[Tuple[int, str]]:
        code, out = self._run_command(["ps", "-eo", "pid=,args="], timeout_sec=15)
        if code != 0:
            return []
        workspace = str(self.app_cfg.workspace.root_dir)
        markers = [
            str(self.app_cfg.workspace.entry_scripts.full_run),
            "run_topic_monitor_loop_linux.py",
            "MediaCrawler/.venv/bin/python main.py --platform zhihu",
        ]
        current_pid = os.getpid()
        found: List[Tuple[int, str]] = []
        seen: set[int] = set()
        for raw in out.splitlines():
            line = raw.strip()
            if not line:
                continue
            parts = line.split(None, 1)
            if len(parts) != 2:
                continue
            pid_text, args = parts
            try:
                pid = int(pid_text)
            except Exception:
                continue
            if pid <= 0 or pid == current_pid or pid in seen:
                continue
            if workspace not in args:
                continue
            if not any(marker in args for marker in markers):
                continue
            seen.add(pid)
            found.append((pid, args))
        return found

    def _terminate_processes(self, pids: List[int], graceful_timeout_sec: float = 6.0) -> List[int]:
        unique_pids = sorted({int(p) for p in pids if int(p) > 0})
        if not unique_pids:
            return []

        for pid in unique_pids:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                continue
            except PermissionError:
                continue

        deadline = time.time() + max(0.5, graceful_timeout_sec)
        while time.time() < deadline:
            alive = [pid for pid in unique_pids if Path(f"/proc/{pid}").exists()]
            if not alive:
                return []
            time.sleep(0.2)

        alive = [pid for pid in unique_pids if Path(f"/proc/{pid}").exists()]
        for pid in alive:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                continue
            except PermissionError:
                continue

        time.sleep(0.2)
        return [pid for pid in unique_pids if Path(f"/proc/{pid}").exists()]

    def _start_selected_profile(self) -> None:
        if self.current_process and self.current_process.state() != QProcess.NotRunning:
            QMessageBox.warning(self, "任务进行中", "当前已有任务在运行。")
            return
        if self.pending_retry_timer and self.pending_retry_timer.isActive():
            QMessageBox.warning(self, "任务进行中", "当前有待执行重试，请先停止。")
            return

        profile = self._selected_profile()
        if not profile.enabled:
            QMessageBox.warning(self, "配置已禁用", f"当前模式已禁用：{profile.name}")
            return

        if not profile.execution.allow_parallel_runs:
            conflicts = self._detect_conflicting_background_runs()
            if conflicts:
                self._append_log("[启动前检查] 检测到后台残留任务，正在自动清理 ...")
                for pid, args in conflicts:
                    self._append_log(f"[冲突进程] pid={pid} cmd={_elide_middle(args, 180)}")
                remaining = self._terminate_processes([pid for pid, _ in conflicts], graceful_timeout_sec=8.0)
                if remaining:
                    msg = "检测到残留任务且未能完全清理，请稍后重试或手动结束进程：\n" + "\n".join(
                        [str(pid) for pid in remaining]
                    )
                    QMessageBox.critical(self, "启动失败", msg)
                    self._append_log("[启动前检查] 清理失败，已取消本次启动")
                    return
                self._append_log("[启动前检查] 后台残留任务已清理，继续启动。")

        preflight_errors = run_preflight_checks(self.app_cfg, profile)
        if preflight_errors:
            QMessageBox.critical(self, "预检失败", "\n".join(preflight_errors))
            self._append_log("[预检失败]")
            for line in preflight_errors:
                self._append_log(f"- {line}")
            return

        try:
            built = build_command(self.app_cfg, profile)
        except CommandBuildError as exc:
            QMessageBox.critical(self, "命令构建失败", str(exc))
            self._append_log(f"[命令构建失败] {exc}")
            return

        self.stop_requested = False
        self.is_paused = False
        self.current_retry_count = 0
        self._drop_current_task_snapshot(remove_snapshot=False)
        self._reset_stage_progress()
        self._reset_run_metrics()
        self.metrics_baseline_notes, self.metrics_baseline_comments = self._collect_runtime_item_counts()
        self.run_started_monotonic = time.monotonic()
        self.stage_started_monotonic = self.run_started_monotonic
        self.metrics_last_total = 0
        self.metrics_last_sample_ts = self.run_started_monotonic
        self._refresh_metrics_labels()
        self._refresh_elapsed_labels_tick()
        self._start_metric_timers()
        self.active_profile_for_run = profile
        self.active_built_command = built
        self._launch_active_command(is_retry=False)

    def _launch_active_command(self, is_retry: bool) -> None:
        profile = self.active_profile_for_run
        built = self.active_built_command
        if not profile or not built:
            return

        self.current_run_id = f"{dt.datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:8]}"
        self.current_started_at = _now_iso()
        self.current_log_path = self.logs_dir / f"{self.current_run_id}.log"
        self.current_log_path.parent.mkdir(parents=True, exist_ok=True)
        self.current_log_path.write_text("", encoding="utf-8")
        if not is_retry:
            self._prepare_task_snapshot()

        process = QProcess(self)
        process.setProcessChannelMode(QProcess.MergedChannels)
        process.setWorkingDirectory(str(self.app_cfg.workspace.root_dir))

        env = QProcessEnvironment.systemEnvironment()
        for k, v in built.env.items():
            env.insert(str(k), str(v))
        process.setProcessEnvironment(env)

        process.readyReadStandardOutput.connect(self._on_process_output)
        process.errorOccurred.connect(self._on_process_error)
        process.finished.connect(self._on_process_finished)

        self.current_process = process
        self.is_paused = False
        self.pause_btn.setText("暂停任务")
        self._update_stage_progress(stage="init", status="running", progress=1, text="任务启动中")
        self._set_running_ui(True, notify_status=True)

        cmd_line = shlex.join(built.argv)
        if is_retry:
            self._append_log(
                f"[重试运行] 第 {self.current_retry_count}/{profile.execution.max_retries} 次重试，run_id={self.current_run_id}"
            )
        else:
            self._append_log(f"[启动] run_id={self.current_run_id}")
            self._append_log(f"[启动] profile={profile.profile_id} | {profile.name}")
        self._append_log(f"[命令] {cmd_line}")

        self._write_log_file(f"[STARTED_AT] {self.current_started_at}\n")
        self._write_log_file(f"[PROFILE] {profile.profile_id}\n")
        self._write_log_file(f"[COMMAND] {cmd_line}\n")

        process.setProgram(built.argv[0])
        process.setArguments(built.argv[1:])
        process.start()

        if not process.waitForStarted(3000):
            err = process.errorString() or "unknown error"
            self._append_log(f"[启动失败] {err}")
            self._write_log_file(f"[START_FAILED] {err}\n")
            self._complete_current_attempt(exit_code=-1, status_override="failed")

    def _toggle_pause_current_process(self) -> None:
        process = self.current_process
        if not process or process.state() == QProcess.NotRunning:
            return
        pid = int(process.processId())
        if pid <= 0:
            self._append_log("[暂停/继续] 无效进程ID，操作取消")
            return
        try:
            if not self.is_paused:
                os.kill(pid, signal.SIGUSR1)
                self.is_paused = True
                self.pause_btn.setText("继续任务")
                self._append_log("[暂停] 已发送暂停信号")
                self._set_status_display(STATUS_CN["paused"], "paused", notify=True)
            else:
                os.kill(pid, signal.SIGUSR2)
                self.is_paused = False
                self.pause_btn.setText("暂停任务")
                self._append_log("[继续] 已发送继续信号")
                self._set_status_display(STATUS_CN["running"], "running", notify=True)
        except Exception as exc:
            self._append_log(f"[暂停/继续失败] {exc}")

    def _stop_current_process(self) -> None:
        if self.pending_retry_timer and self.pending_retry_timer.isActive() and (
            not self.current_process or self.current_process.state() == QProcess.NotRunning
        ):
            self.stop_requested = True
            self.pending_retry_timer.stop()
            self.pending_retry_timer = None
            self._append_log("[停止] 已取消待执行重试")
            self._set_running_ui(False, status_override=STATUS_CN["cancelled"], status_style="cancelled", notify_status=True)
            self._reset_run_context(set_idle_status=False)
            QTimer.singleShot(2500, lambda: self._set_status_display("空闲", "idle", notify=False))
            return

        process = self.current_process
        if not process or process.state() == QProcess.NotRunning:
            return

        self.stop_requested = True
        timeout = self.active_profile_for_run.execution.stop_timeout_sec if self.active_profile_for_run else 30
        self._append_log(f"[停止] 已发送停止信号，超时 {timeout} 秒后将强制终止")
        process.terminate()
        QTimer.singleShot(timeout * 1000, self._force_kill_if_needed)

    def _force_kill_if_needed(self) -> None:
        process = self.current_process
        if not process or process.state() == QProcess.NotRunning:
            return
        self._append_log("[停止] 超时未退出，执行强制终止")
        process.kill()

    def _on_process_output(self) -> None:
        process = self.current_process
        if not process:
            return
        chunk = bytes(process.readAllStandardOutput()).decode("utf-8", errors="replace")
        if not chunk:
            return
        for line in chunk.replace("\r", "\n").splitlines():
            self._parse_stage_event_line(line)
        self._write_log_file(chunk)
        self._append_log(chunk.rstrip("\n"))

    def _on_process_error(self, error: QProcess.ProcessError) -> None:
        process = self.current_process
        err_text = process.errorString() if process else "unknown"
        self._append_log(f"[进程错误] type={int(error)} detail={err_text}")

    def _on_process_finished(self, exit_code: int, _exit_status: QProcess.ExitStatus) -> None:
        self._complete_current_attempt(exit_code=int(exit_code), status_override=None)

    def _complete_current_attempt(self, exit_code: int, status_override: Optional[str]) -> None:
        ended_at = _now_iso()
        attempt_run_id = self.current_run_id
        task_snapshot_dir = self.current_task_snapshot_dir
        profile = self.active_profile_for_run
        built = self.active_built_command
        self._refresh_run_metrics_tick(force=True)

        if profile is None:
            try:
                profile = self._selected_profile()
            except Exception:
                profile = None

        if status_override is not None:
            status = status_override
        elif self.stop_requested:
            status = "cancelled"
        elif exit_code == 0:
            status = "success"
        else:
            status = "failed"

        command_line = shlex.join(built.argv) if built else ""
        preset = built.preset if built else (profile.pipeline.preset if profile else "")

        if profile is not None:
            record = RunRecord(
                run_id=self.current_run_id,
                profile_id=profile.profile_id,
                profile_name=profile.name,
                preset=preset,
                status=status,
                started_at=self.current_started_at,
                ended_at=ended_at,
                duration_sec=_seconds_between(self.current_started_at, ended_at),
                exit_code=int(exit_code),
                command_line=command_line,
                log_path=str(self.current_log_path) if self.current_log_path else "",
            )
            append_history(self.history_path, record)

        self._reload_history()
        self._refresh_results()

        should_retry = (
            profile is not None
            and built is not None
            and status == "failed"
            and (not self.stop_requested)
            and profile.execution.retry_enabled
            and self.current_retry_count < profile.execution.max_retries
        )

        self.current_process = None
        self.current_run_id = ""
        self.current_started_at = ""
        self.current_log_path = None
        self.is_paused = False
        self.pause_btn.setText("暂停任务")

        if should_retry:
            self.current_retry_count += 1
            delay = profile.execution.retry_delay_sec
            self._append_log(
                f"[重试] 计划第 {self.current_retry_count}/{profile.execution.max_retries} 次重试，{delay} 秒后执行"
            )
            if self.pending_retry_timer and self.pending_retry_timer.isActive():
                self.pending_retry_timer.stop()
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._run_pending_retry)
            timer.start(delay * 1000)
            self.pending_retry_timer = timer
            self._set_running_ui(
                True,
                status_override=f"重试等待({self.current_retry_count}/{profile.execution.max_retries})",
                status_style="retry",
                notify_status=True,
            )
            return

        final_text = STATUS_CN.get(status, status)
        if status == "success":
            self._update_stage_progress(stage="completed", status="success", progress=100, text="任务已完成")
        elif status == "failed":
            pct = self.last_non_terminal_progress if self.last_non_terminal_progress > 0 else max(int(self.stage_progress.value()), 1)
            self._update_stage_progress(stage="completed", status="failed", progress=pct, text="任务失败")
        elif status == "cancelled":
            pct = self.last_non_terminal_progress if self.last_non_terminal_progress > 0 else max(int(self.stage_progress.value()), 1)
            self._update_stage_progress(stage="completed", status="cancelled", progress=pct, text="任务已取消")
        self._append_log(f"[结束] 状态={final_text} exit_code={exit_code}")
        self._set_running_ui(False, status_override=final_text, status_style=status, notify_status=True)

        if status == "success":
            self._drop_current_task_snapshot(remove_snapshot=True)
        elif status in {"failed", "cancelled"}:
            self._register_discard_candidate(run_id=attempt_run_id, status=status, snapshot_dir=task_snapshot_dir)
            self._drop_current_task_snapshot(remove_snapshot=False)

        self._reset_run_context(set_idle_status=False)

        def _restore_idle_status() -> None:
            running = self.current_process is not None and self.current_process.state() != QProcess.NotRunning
            retry_waiting = self.pending_retry_timer is not None and self.pending_retry_timer.isActive()
            if not running and not retry_waiting:
                self._set_status_display("空闲", "idle", notify=False)

        QTimer.singleShot(2800, _restore_idle_status)

    def _run_pending_retry(self) -> None:
        self.pending_retry_timer = None
        if self.stop_requested:
            self._append_log("[重试] 已取消，不再重试")
            self._reset_run_context()
            return
        self._launch_active_command(is_retry=True)

    def _reset_run_context(self, set_idle_status: bool = True) -> None:
        if self.pending_retry_timer and self.pending_retry_timer.isActive():
            self.pending_retry_timer.stop()
        self.pending_retry_timer = None
        self._stop_metric_timers()
        self._drop_current_task_snapshot(remove_snapshot=False)
        self.current_process = None
        self.current_run_id = ""
        self.current_started_at = ""
        self.current_log_path = None
        self.active_profile_for_run = None
        self.active_built_command = None
        self.current_retry_count = 0
        self.stop_requested = False
        self.is_paused = False
        self.pause_btn.setText("暂停任务")
        self._set_running_ui(False, update_status=set_idle_status, notify_status=False)
        self._update_discard_status_ui()

    def _reload_history(self) -> None:
        self.history_rows = load_history(self.history_path)
        self.history_list.clear()

        for rec in self.history_rows:
            status_cn = STATUS_CN.get(rec.status, rec.status)
            text = (
                f"{rec.started_at} | {rec.profile_name} | {status_cn} | "
                f"退出码 {rec.exit_code} | {rec.duration_sec}s"
            )
            self.history_list.addItem(QListWidgetItem(text))

        if self.history_rows:
            self.history_list.setCurrentRow(0)
        else:
            self.history_detail.clear()

    def _on_history_selected(self, row: int) -> None:
        if row < 0 or row >= len(self.history_rows):
            self.history_detail.clear()
            return

        rec = self.history_rows[row]
        lines = [
            f"run_id: {rec.run_id}",
            f"profile: {rec.profile_id} ({rec.profile_name})",
            f"preset: {rec.preset}",
            f"status: {STATUS_CN.get(rec.status, rec.status)}",
            f"started_at: {rec.started_at}",
            f"ended_at: {rec.ended_at}",
            f"duration_sec: {rec.duration_sec}",
            f"exit_code: {rec.exit_code}",
            f"log_path: {rec.log_path}",
            f"command: {rec.command_line}",
        ]
        self.history_detail.setPlainText("\n".join(lines))

    def _result_root_and_patterns(self) -> Tuple[Path, List[str]]:
        key = str(self.result_type_combo.currentData() or "raw_json")
        runtime_root = self.app_cfg.workspace.runtime_root
        state_root = self.app_cfg.workspace.state_root
        mapping: Dict[str, Tuple[Path, List[str]]] = {
            "raw_json": (runtime_root / "data" / "raw", ["*.json"]),
            "keyword_targets": (state_root / "keyword_targets", ["*.json"]),
            "question_answer_targets": (state_root / "question_answer_targets", ["*.json"]),
            "runs": (runtime_root / "out" / "topic_monitor" / "runs", ["*.json", "*.md"]),
            "logs": (state_root / "logs", ["*.log", "*.txt"]),
        }
        return mapping.get(key, mapping["raw_json"])

    def _scan_result_files(self) -> List[Path]:
        root, patterns = self._result_root_and_patterns()
        if not root.exists():
            return []
        found: List[Path] = []
        for pattern in patterns:
            found.extend([p for p in root.rglob(pattern) if p.is_file()])
        deduped = list({p.resolve() for p in found})
        deduped.sort(key=lambda x: x.stat().st_mtime if x.exists() else 0.0, reverse=True)
        return deduped

    def _refresh_results(self, *_args: object) -> None:
        keyword = self.result_keyword_edit.text().strip().lower()
        sort_mode = str(self.result_sort_combo.currentData() or "mtime_desc")
        recent_days = int(self.result_recent_combo.currentData() or 0)
        recent_seconds = recent_days * 86400
        now_ts = dt.datetime.now().timestamp()

        self.result_all_paths = self._scan_result_files()
        self.result_visible_paths = []
        self.result_list.clear()

        entries: List[Tuple[Path, str, float, float]] = []
        for path in self.result_all_paths:
            try:
                stat = path.stat()
            except Exception:
                continue

            rel = str(path)
            try:
                rel = str(path.relative_to(self.app_cfg.workspace.runtime_root))
            except Exception:
                try:
                    rel = str(path.relative_to(self.app_cfg.workspace.state_root))
                except Exception:
                    rel = str(path)

            if keyword and keyword not in rel.lower():
                continue
            if recent_seconds > 0 and now_ts - stat.st_mtime > recent_seconds:
                continue

            entries.append((path, rel, float(stat.st_mtime), stat.st_size / 1024.0))

        if sort_mode == "mtime_asc":
            entries.sort(key=lambda x: x[2])
        elif sort_mode == "size_desc":
            entries.sort(key=lambda x: x[3], reverse=True)
        elif sort_mode == "size_asc":
            entries.sort(key=lambda x: x[3])
        else:
            entries.sort(key=lambda x: x[2], reverse=True)

        self.result_visible_paths = [x[0] for x in entries]
        for path, rel, mtime_ts, size_kb in entries:
            mtime = dt.datetime.fromtimestamp(mtime_ts).strftime("%Y-%m-%d %H:%M")
            item = QListWidgetItem(f"{mtime} | {size_kb:8.1f} KB | {_elide_middle(rel, max_len=90)}")
            item.setToolTip(str(path))
            self.result_list.addItem(item)

        range_text = self.result_recent_combo.currentText()
        sort_text = self.result_sort_combo.currentText()
        self.result_detail_edit.setPlainText(
            f"总文件数：{len(self.result_all_paths)}\n"
            f"筛选后：{len(self.result_visible_paths)}\n"
            f"排序：{sort_text}\n"
            f"时间范围：{range_text}"
        )
        self._update_result_action_buttons()

    def _current_result_path(self) -> Optional[Path]:
        idx = self.result_list.currentRow()
        if idx < 0 or idx >= len(self.result_visible_paths):
            return None
        return self.result_visible_paths[idx]

    def _update_result_action_buttons(self) -> None:
        selected = self._current_result_path() is not None
        has_items = bool(self.result_visible_paths)
        self.result_open_selected_btn.setEnabled(selected)
        self.result_open_parent_btn.setEnabled(selected)
        self.result_export_selected_btn.setEnabled(selected)
        self.result_export_filtered_btn.setEnabled(has_items)

    def _on_result_selected(self, _row: int = -1) -> None:
        path = self._current_result_path()
        if not path:
            self.result_detail_edit.setPlainText(
                f"总文件数：{len(self.result_all_paths)}\n筛选后：{len(self.result_visible_paths)}"
            )
            self._update_result_action_buttons()
            return

        stat = path.stat()
        lines = [
            f"文件：{path.name}",
            f"完整路径：{path}",
            f"大小：{stat.st_size / 1024.0:.2f} KB",
            f"修改时间：{dt.datetime.fromtimestamp(stat.st_mtime).strftime('%Y-%m-%d %H:%M:%S')}",
        ]

        try:
            if path.suffix.lower() in {".json", ".txt", ".md", ".csv", ".log"}:
                preview = path.read_text(encoding="utf-8", errors="replace")[:1200]
                if preview.strip():
                    lines.append("\n预览：")
                    lines.append(preview)
        except Exception:
            pass

        self.result_detail_edit.setPlainText("\n".join(lines))
        self._update_result_action_buttons()

    def _choose_export_dir(self) -> None:
        current = self.result_export_dir_edit.text().strip() or str(self.app_cfg.workspace.state_root / "exports")
        chosen = QFileDialog.getExistingDirectory(self, "选择导出目录", current)
        if chosen:
            self.result_export_dir_edit.setText(chosen)

    def _open_selected_result(self) -> None:
        path = self._current_result_path()
        if not path:
            QMessageBox.information(self, "未选择", "请先在列表中选择一个结果文件。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _open_selected_parent(self) -> None:
        path = self._current_result_path()
        if not path:
            QMessageBox.information(self, "未选择", "请先在列表中选择一个结果文件。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    def _export_selected_results(self) -> None:
        path = self._current_result_path()
        if not path:
            QMessageBox.information(self, "未选择", "请先在列表中选择一个结果文件。")
            return
        count, batch_dir = self._export_files([path], show_message=True)
        if count >= 0:
            self._append_log(f"[导出] 已导出 {count} 个文件 -> {batch_dir}")

    def _export_filtered_results(self) -> None:
        if not self.result_visible_paths:
            QMessageBox.information(self, "无结果", "当前筛选没有可导出的结果文件。")
            return
        count, batch_dir = self._export_files(self.result_visible_paths, show_message=True)
        if count >= 0:
            self._append_log(f"[导出] 已导出 {count} 个文件 -> {batch_dir}")

    def _export_files(self, paths: List[Path], show_message: bool = True) -> Tuple[int, Optional[Path]]:
        export_dir = Path(self.result_export_dir_edit.text().strip() or str(self.app_cfg.workspace.state_root / "exports"))
        try:
            export_dir.mkdir(parents=True, exist_ok=True)
        except Exception as exc:
            if show_message:
                QMessageBox.critical(self, "导出失败", f"无法创建导出目录：{exc}")
            return -1, None

        ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
        batch_dir = export_dir / f"导出批次_{ts}"
        batch_dir.mkdir(parents=True, exist_ok=True)

        count = 0
        for src in paths:
            if not src.exists() or not src.is_file():
                continue
            try:
                rel = Path("runtime") / src.relative_to(self.app_cfg.workspace.runtime_root)
            except Exception:
                try:
                    rel = Path("state") / src.relative_to(self.app_cfg.workspace.state_root)
                except Exception:
                    rel = Path("misc") / src.name

            dst = batch_dir / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            count += 1

        if show_message:
            QMessageBox.information(self, "导出完成", f"已导出 {count} 个文件。\n目录：{batch_dir}")
        return count, batch_dir

    def _run_command(self, argv: List[str], cwd: Optional[Path] = None, timeout_sec: int = 180) -> Tuple[int, str]:
        try:
            completed = subprocess.run(
                argv,
                cwd=str(cwd) if cwd else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
            )
        except FileNotFoundError as exc:
            return 127, str(exc)
        except subprocess.TimeoutExpired:
            return 124, f"命令超时（>{timeout_sec}s）：{' '.join(argv)}"
        out = (completed.stdout or "").strip()
        err = (completed.stderr or "").strip()
        text = out if out else ""
        if err:
            text = f"{text}\n{err}".strip()
        return int(completed.returncode), text

    def _bundle_script(self, name: str) -> Path:
        return self.app_cfg.workspace.bundle_root / name

    def _install_service(self) -> None:
        script = self._bundle_script("install_systemd_user_service.sh")
        if not script.exists():
            self._append_stability(f"[失败] 脚本不存在：{script}")
            return
        code, out = self._run_command([str(script)], cwd=self.app_cfg.workspace.bundle_root, timeout_sec=180)
        self._append_stability(f"[安装守护服务] exit={code}\n{out}")

    def _uninstall_service(self) -> None:
        script = self._bundle_script("uninstall_systemd_user_service.sh")
        if not script.exists():
            self._append_stability(f"[失败] 脚本不存在：{script}")
            return
        code, out = self._run_command([str(script)], cwd=self.app_cfg.workspace.bundle_root, timeout_sec=120)
        self._append_stability(f"[卸载守护服务] exit={code}\n{out}")

    def _query_service_status(self) -> None:
        if shutil.which("systemctl") is None:
            self._append_stability("systemctl 不可用，无法查询服务状态。")
            return
        code, out = self._run_command(["systemctl", "--user", "is-active", SERVICE_MAIN], timeout_sec=20)
        value = out.splitlines()[-1].strip() if out else f"exit={code}"
        self._append_stability(f"[服务状态] {SERVICE_MAIN}: {value}")

    def _run_systemctl_action(self, action: str) -> None:
        if shutil.which("systemctl") is None:
            self._append_stability("systemctl 不可用，无法执行该操作。")
            return
        code, out = self._run_command(["systemctl", "--user", action, SERVICE_MAIN], timeout_sec=90)
        self._append_stability(f"[服务{action}] exit={code}\n{out}")
        self._query_service_status()

    def _run_collect_status_script(self) -> None:
        script = self._bundle_script("check_collect_status.sh")
        if not script.exists():
            self._append_stability(f"[失败] 脚本不存在：{script}")
            return
        code, out = self._run_command([str(script)], cwd=self.app_cfg.workspace.bundle_root, timeout_sec=120)
        self._append_stability(f"[状态脚本检查] exit={code}\n{out}")

    def _run_health_check(self, log_to_panel: bool) -> str:
        now = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        lines: List[str] = [f"健康检查时间：{now}"]

        root = self.app_cfg.workspace.root_dir
        bundle = self.app_cfg.workspace.bundle_root
        runtime = self.app_cfg.workspace.runtime_root
        state_root = self.app_cfg.workspace.state_root

        lines.append(f"workspace.root_dir: {'OK' if root.exists() else 'MISSING'} ({root})")
        lines.append(f"workspace.bundle_root: {'OK' if bundle.exists() else 'MISSING'} ({bundle})")
        lines.append(f"workspace.runtime_root: {'OK' if runtime.exists() else 'MISSING'} ({runtime})")
        lines.append(f"workspace.state_root: {'OK' if state_root.exists() else 'MISSING'} ({state_root})")

        for script in [
            self.app_cfg.workspace.entry_scripts.full_run,
            self._bundle_script("install_systemd_user_service.sh"),
            self._bundle_script("check_collect_status.sh"),
        ]:
            exists = script.exists() and script.is_file()
            executable = exists and bool(script.stat().st_mode & 0o111)
            lines.append(f"script: {'OK' if exists else 'MISSING'} {'EXEC' if executable else 'NOEXEC'} ({script})")

        try:
            usage = shutil.disk_usage(runtime if runtime.exists() else root)
            free_gb = usage.free / (1024**3)
            total_gb = usage.total / (1024**3)
            lines.append(f"磁盘剩余：{free_gb:.2f}GB / {total_gb:.2f}GB")
        except Exception as exc:
            lines.append(f"磁盘信息获取失败：{exc}")

        if self.current_process and self.current_process.state() != QProcess.NotRunning:
            lines.append("当前任务状态：运行中")
        elif self.pending_retry_timer and self.pending_retry_timer.isActive():
            lines.append("当前任务状态：重试等待中")
        else:
            lines.append("当前任务状态：空闲")

        history = load_history(self.history_path)
        if history:
            latest = history[0]
            profile_label = latest.profile_name.strip() if latest.profile_name.strip() else latest.profile_id
            lines.append(
                f"最近一次运行：{latest.started_at} | {profile_label} | {STATUS_CN.get(latest.status, latest.status)}"
            )
        else:
            lines.append("最近一次运行：无记录")

        if shutil.which("systemctl") is None:
            lines.append("systemctl：不可用")
        else:
            code, out = self._run_command(["systemctl", "--user", "is-active", SERVICE_MAIN], timeout_sec=20)
            value = out.splitlines()[-1].strip() if out else f"exit={code}"
            lines.append(f"{SERVICE_MAIN}: {value}")

        text = "\n".join(lines)
        if log_to_panel:
            self._append_stability(text)
        return text

    def closeEvent(self, event) -> None:  # type: ignore[override]
        running = self.current_process is not None and self.current_process.state() != QProcess.NotRunning
        retry_waiting = self.pending_retry_timer is not None and self.pending_retry_timer.isActive()
        if not running and not retry_waiting:
            event.accept()
            return

        reply = QMessageBox.question(
            self,
            "确认退出",
            "当前仍有任务在运行或重试等待中。退出将停止任务，是否继续？",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            event.ignore()
            return

        if retry_waiting and self.pending_retry_timer:
            self.pending_retry_timer.stop()
            self.pending_retry_timer = None

        if running and self.current_process:
            self.stop_requested = True
            self.current_process.terminate()
            if not self.current_process.waitForFinished(2500):
                self.current_process.kill()
                self.current_process.waitForFinished(1500)

        event.accept()
