"""Trade 和 Hermes 数据目录的纯路径解析，不加载安装、备份或升级逻辑。"""

import os
from pathlib import Path


def _get_hermes_home() -> Path:
    """解析 Hermes 安装根目录（HERMES_HOME 环境变量 → 平台默认路径）。

    镜像 hermes_constants.get_hermes_home() 实现，避免 import 循环依赖。
    """
    val = os.environ.get("HERMES_HOME", "").strip()
    if val:
        return Path(val)  # 显式设置了 HERMES_HOME，直接使用
    if os.name == "nt":  # Windows 未指定目录时沿用本地应用数据目录
        _local = os.environ.get(
            "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
        )
        return Path(_local) / "hermes"
    return Path.home() / ".hermes"


def _get_trade_home() -> Path:
    """解析 Trade 用户数据目录（TRADE_HOME 环境变量 → 平台默认路径）。

    macOS/Linux: ~/.trade/
    Windows:     %LOCALAPPDATA%\\trade\\
    """
    val = os.environ.get("TRADE_HOME", "").strip()
    if val:  # 显式配置优先于平台默认目录
        return Path(val)
    if os.name == "nt":  # 与 Windows 安装器的数据目录保持一致
        local_appdata = os.environ.get(
            "LOCALAPPDATA", str(Path.home() / "AppData" / "Local")
        )
        return Path(local_appdata) / "trade"
    return Path.home() / ".trade"
