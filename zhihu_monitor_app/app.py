#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .core.config_manager import ConfigError, resolve_config_path
from .version_info import APP_VERSION


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="知乎采集器应用")
    parser.add_argument("--config", default="", help="配置文件路径（JSON）")
    parser.add_argument("--version", action="version", version=f"zhihu-collector-app {APP_VERSION}")
    return parser.parse_args()


def _command_exists(cmd: str) -> bool:
    from shutil import which

    return which(cmd) is not None


def _is_process_running(name: str) -> bool:
    try:
        result = subprocess.run(
            ["pgrep", "-x", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            text=False,
        )
        return result.returncode == 0
    except Exception:
        return False


def _pyside_has_fcitx_plugin() -> bool:
    py = f"python{sys.version_info.major}.{sys.version_info.minor}"
    plugin_dir = Path(sys.executable).resolve().parent.parent / "lib" / py / "site-packages" / "PySide6" / "Qt" / "plugins" / "platforminputcontexts"
    if not plugin_dir.exists():
        return False
    return any("fcitx" in p.name.lower() for p in plugin_dir.glob("*.so"))


def _prepare_input_method_env() -> None:
    """Normalize IM env for PySide6 to avoid Chinese input failure in keyword editor."""
    if sys.platform != "linux":
        return

    override = os.environ.get("ZHIHU_QT_IM_MODULE_OVERRIDE", "").strip()
    if override:
        os.environ["QT_IM_MODULE"] = override
        return

    has_fcitx = _is_process_running("fcitx5") or _is_process_running("fcitx")
    has_ibus = _is_process_running("ibus-daemon")
    qt_im = os.environ.get("QT_IM_MODULE", "").strip().lower()
    xmods = os.environ.get("XMODIFIERS", "").strip().lower()

    if qt_im in {"fcitx", "fcitx5"} or xmods in {"@im=fcitx", "@im=fcitx5"}:
        has_fcitx = True
    elif qt_im == "ibus" or xmods == "@im=ibus":
        has_ibus = True
    elif _command_exists("fcitx5-remote") or _command_exists("fcitx-remote"):
        has_fcitx = True
    elif _command_exists("ibus"):
        has_ibus = True

    if has_fcitx:
        os.environ["XMODIFIERS"] = "@im=fcitx"
        os.environ["GTK_IM_MODULE"] = "fcitx"
        # PySide6 wheels commonly miss fcitx/fcitx5 platforminputcontext plugin.
        # Fallback to XIM to keep Chinese typing usable in Qt widgets.
        os.environ["QT_IM_MODULE"] = "fcitx" if _pyside_has_fcitx_plugin() else "xim"
        return

    if has_ibus:
        os.environ["XMODIFIERS"] = "@im=ibus"
        os.environ["GTK_IM_MODULE"] = "ibus"
        os.environ["QT_IM_MODULE"] = "ibus"


def main() -> int:
    args = parse_args()
    config_path: Path = resolve_config_path(args.config)
    _prepare_input_method_env()

    try:
        from PySide6.QtWidgets import QApplication, QMessageBox
    except Exception as exc:
        print("缺少 PySide6，请先执行：pip install -r zhihu_collector_app/zhihu_monitor_app/requirements.txt")
        print(f"导入错误：{exc}")
        return 2

    app = QApplication.instance() or QApplication(sys.argv)
    try:
        from .ui.main_window import MainWindow
        window = MainWindow(config_path=config_path)
        window.show()
        return app.exec()
    except ConfigError as exc:
        QMessageBox.critical(None, "配置错误", str(exc))
        return 1
    except Exception as exc:
        print(f"应用启动失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
