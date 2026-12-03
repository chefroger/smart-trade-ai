"""
Trade AI Assistant — 打包态运行时判定、内置 Hermes 元数据与离线安全版本检查。

本模块是「开发态（git clone）」与「打包态（PyInstaller onedir 安装包）」的统一分流口：
  - 打包态只使用安装包内随附的裁剪版 Hermes 快照（不读取机器上另装的 Hermes）；
  - 用户数据（~/.trade 与 ~/.hermes）依然沿用用户目录，不迁移、不覆盖；
  - 打包态彻底关闭 Hermes/Trade 后台自升级，仅通过纯标准库 HTTPS 做版本号比对并给出
    站内下载链接，断网或异常一律 fail-open，不阻断启动与使用。
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

# ==== 常量配置 ================================================================

# 内置 Hermes 冻结快照版本口径（与 scripts/prepare_hermes_snapshot.py 保持一致）
FROZEN_HERMES_VERSION = "0.23.6"
FROZEN_HERMES_TAG = "v0.23.6"
FROZEN_HERMES_COMMIT = "a6d60eda2aa6d0bf59189a79647ca8e35600a141"

# 版本检查与站内下载地址（Hostinger 站内分发上线后只需替换以下两行常量）
PACKAGED_VERSION_CHECK_URL = (
    "https://api.github.com/repos/chefroger/smart-trade-ai/releases/latest"
)
PACKAGED_DOWNLOAD_URL = (
    "https://github.com/chefroger/smart-trade-ai/releases/latest"
)

_DEFAULT_CHECK_TIMEOUT = 5.0
_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})


# ==== 打包态判定与路径定位 ====================================================


def is_packaged() -> bool:
    """判断当前进程是否运行在独立安装包（PyInstaller frozen）模式下。

    支持通过环境变量 ``TRADE_PACKAGED`` 显式覆盖（便于单测与诊断验证）：
      - 显式设为 0/false/no/off → False
      - 显式设为 1/true/yes/on  → True
      - 未设置时以 ``getattr(sys, "frozen", False)`` 为准
    """
    override = os.environ.get("TRADE_PACKAGED", "").strip().lower()
    if override in _TRUTHY:
        # 环境变量显式开启打包态（主要用于测试和本地模拟）
        return True
    if override in _FALSY:
        # 环境变量显式关闭打包态
        return False
    return bool(getattr(sys, "frozen", False))


def bundled_root() -> Path | None:
    """返回打包态资源根目录；非打包态且未设置测试覆盖时返回 None。"""
    env_root = os.environ.get("TRADE_PACKAGED_ROOT", "").strip()
    if env_root:
        # 测试或自定义启动器指定了打包根目录时优先采用
        cand = Path(env_root)
        return cand if cand.is_dir() else None
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        # PyInstaller onedir/onefile 运行时提供的资源目录（_internal 或解压目录）
        return Path(meipass)
    if getattr(sys, "frozen", False):
        # 兜底：部分冻结环境下直接取可执行文件所在目录
        return Path(sys.executable).resolve().parent
    return None


def bundled_hermes_dir() -> Path | None:
    """定位安装包内置的 Hermes 快照目录（必须含 ``hermes_cli/``）；不存在返回 None。"""
    root = bundled_root()
    if root is None:
        # 非打包态或无法解析资源根目录
        return None
    for candidate in (root / "hermes-agent", root / "_internal" / "hermes-agent"):
        if (candidate / "hermes_cli").is_dir():
            # 确认目录内确实包含 hermes_cli 包才视为有效快照
            return candidate
    return None


def read_bundled_hermes_version() -> dict[str, Any] | None:
    """读取包内 ``HERMES_VERSION`` 文件（记录冻结快照版本与 commit）；缺失或损坏返回 None。"""
    candidates: list[Path] = []
    hermes_dir = bundled_hermes_dir()
    if hermes_dir is not None:
        candidates.append(hermes_dir / "HERMES_VERSION")
    root = bundled_root()
    if root is not None:
        candidates.append(root / "HERMES_VERSION")

    for path in candidates:
        if not path.is_file():
            continue
        try:
            raw = path.read_text(encoding="utf-8").strip()
            if not raw:
                continue
            if raw.startswith("{"):
                data = json.loads(raw)
                if isinstance(data, dict):
                    return {
                        "version": str(data.get("version") or "").strip(),
                        "tag": str(data.get("tag") or "").strip(),
                        "commit": str(data.get("commit") or "").strip(),
                        "built_at": str(data.get("built_at") or "").strip(),
                        "path": str(path),
                    }
            # 兼容纯文本格式（第 1 行版本号，第 2 行可选 commit）
            lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
            return {
                "version": lines[0] if lines else "",
                "tag": f"v{lines[0]}" if lines else "",
                "commit": lines[1] if len(lines) > 1 else "",
                "built_at": "",
                "path": str(path),
            }
        except Exception:
            # fail-open：版本文件损坏不能阻塞启动或诊断页
            continue
    return None


# ==== 打包态版本检查（无 git、不自动下载、fail-open） =========================


def resolve_download_url() -> str:
    """解析站内下载页地址（环境变量优先，默认取模块常量）。"""
    env_url = os.environ.get("TRADE_DOWNLOAD_URL", "").strip()
    if env_url:
        # 允许运维或测试通过环境变量临时切换下载地址
        return env_url
    return PACKAGED_DOWNLOAD_URL


def resolve_version_check_url() -> str:
    """解析最新版本检查地址（环境变量优先，默认取模块常量）。"""
    env_url = os.environ.get("TRADE_VERSION_CHECK_URL", "").strip()
    if env_url:
        # 允许切换至站内 version.json 端点
        return env_url
    return PACKAGED_VERSION_CHECK_URL


def _normalize_version_str(raw: str) -> str:
    """去除版本号前导 ``v``/``V`` 与空白，便于 PEP 440 比较。"""
    text = str(raw or "").strip()
    if text.startswith(("v", "V")):
        # 兼容 GitHub release tag（如 v0.9.72）
        text = text[1:].strip()
    return text


def _is_newer(latest: str, current: str) -> bool:
    """判断 ``latest`` 是否严格高于 ``current``；任一方不可解析时保守返回 False。"""
    if not latest or not current:
        return False
    try:
        from packaging.version import InvalidVersion, Version

        return Version(latest) > Version(current)
    except (ImportError, InvalidVersion):
        # 无法解析版本号时不误报有更新
        return False


def check_packaged_update(
    current_version: str,
    *,
    timeout: float = _DEFAULT_CHECK_TIMEOUT,
    opener: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """在打包态下执行纯 HTTPS 版本检查：只比对版本号并给出下载链接，绝不自动下载或替换。

    兼容两种响应结构：
      1. GitHub Releases API：``{"tag_name": "v0.9.72", "html_url": "..."}``
      2. 站内静态 JSON：``{"version": "0.9.72", "download_url": "..."}``

    任何网络错误、超时或解析失败均 fail-open 返回 ``ok=False, has_update=False``，绝不抛异常。
    """
    cur = _normalize_version_str(current_version)
    download_url = resolve_download_url()
    check_url = resolve_version_check_url()

    result: dict[str, Any] = {
        "ok": False,
        "packaged": True,
        "current_version": cur,
        "latest_version": None,
        "has_update": False,
        "download_url": download_url,
        "message": "",
    }

    req = urllib.request.Request(
        check_url,
        headers={
            "Accept": "application/json",
            "User-Agent": f"SmartTradeAI/{cur or '0.0.0'}",
        },
        method="GET",
    )
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        # 断网或服务端不可达：静默降级，绝不阻断使用
        result["error"] = str(exc)
        result["message"] = "当前无法连接更新服务器（离线模式下可正常使用）。"
        return result
    except Exception as exc:
        # 兜底捕获未预期异常，保持 fail-open
        result["error"] = str(exc)
        result["message"] = "版本检查暂时不可用。"
        return result

    if not isinstance(data, dict):
        result["error"] = "invalid version payload"
        result["message"] = "版本信息格式异常。"
        return result

    latest_raw = str(data.get("version") or data.get("tag_name") or "").strip()
    latest = _normalize_version_str(latest_raw)
    if not latest:
        result["error"] = "missing version field"
        result["message"] = "未获取到最新版本号。"
        return result

    # 若服务端返回了明确的 download_url（站内 JSON 场景），且用户未通过环境变量覆盖，则优先采用
    if not os.environ.get("TRADE_DOWNLOAD_URL", "").strip():
        remote_dl = str(data.get("download_url") or "").strip()
        if remote_dl:
            download_url = remote_dl

    has_update = _is_newer(latest, cur)
    result["ok"] = True
    result["latest_version"] = latest
    result["has_update"] = has_update
    result["download_url"] = download_url
    if has_update:
        result["message"] = f"发现新版本 v{latest}（当前 v{cur or '?'}），请前往下载页获取最新安装包。"
    else:
        result["message"] = f"当前已是最新版本（v{cur or latest}）。"
    return result
