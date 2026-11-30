"""单工具硬超时配置解析（问题 2-C）。

从 `trade/tool_timeouts.toml` 读取按类别划分的默认超时（网页抓取 60s、浏览器 120s、
搜索 30s，其余默认不限），并支持通过环境变量 `TRADE_TOOL_TIMEOUTS` 覆盖。
"""

from __future__ import annotations

import logging
import os
from functools import lru_cache
from pathlib import Path

_log = logging.getLogger(__name__)

try:
    import tomllib
except ImportError:  # pragma: no cover — Python 3.11+ 内置 tomllib
    import tomli as tomllib  # type: ignore[no-redef]


_CONFIG_PATH = Path(__file__).resolve().parent / "tool_timeouts.toml"


def _enforce_budget_margin(secs: float, budget: float | None, cat_name: str) -> float:
    """保证硬超时 >= 提供商总预算 + 10s，不足时自动抬高并记录 warning。"""
    if isinstance(budget, (int, float)) and float(budget) > 0:
        min_secs = float(budget) + 10.0
        if secs < min_secs:
            _log.warning(
                "tool_timeouts [%s] timeout_seconds=%s < provider_budget_seconds(%s)+10，已自动抬高至 %s",
                cat_name,
                secs,
                budget,
                min_secs,
            )
            return min_secs
    return secs


@lru_cache(maxsize=1)
def _load_config_rules() -> tuple[tuple[str, float], ...]:
    """加载 `trade/tool_timeouts.toml` 中的 (模式, 超时秒数) 规则列表。"""
    if not _CONFIG_PATH.is_file():
        return ()
    try:
        raw = tomllib.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — 配置损坏时降级为不限，不阻塞对话
        return ()

    rules: list[tuple[str, float]] = []
    categories = raw.get("categories")
    if isinstance(categories, dict):
        for cat_name, cfg in categories.items():
            if not isinstance(cfg, dict):
                continue
            secs = cfg.get("timeout_seconds")
            patterns = cfg.get("patterns")
            if not isinstance(secs, (int, float)) or secs <= 0:
                continue
            if not isinstance(patterns, list):
                continue
            eff_secs = _enforce_budget_margin(
                float(secs), cfg.get("provider_budget_seconds"), str(cat_name)
            )
            for pat in patterns:
                if isinstance(pat, str) and pat.strip():
                    rules.append((pat.strip().lower(), eff_secs))
    return tuple(rules)


def resolve_search_provider_budget(default: float = 25.0) -> float:
    """读取 `[categories.search].provider_budget_seconds`，缺失或异常时返回 default。"""
    if not _CONFIG_PATH.is_file():
        return default
    try:
        raw = tomllib.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
        val = ((raw.get("categories") or {}).get("search") or {}).get("provider_budget_seconds")
        if isinstance(val, (int, float)) and float(val) > 0:
            return float(val)
    except Exception:  # noqa: BLE001
        pass
    return default


def _parse_env_overrides() -> list[tuple[str, float]]:
    """解析 `TRADE_TOOL_TIMEOUTS` 环境变量（格式 `name=sec,prefix=sec`）。"""
    raw = (os.environ.get("TRADE_TOOL_TIMEOUTS") or "").strip()
    if not raw:
        return []
    overrides: list[tuple[str, float]] = []
    for item in raw.split(","):
        part = item.strip()
        if not part or "=" not in part:
            continue
        key, val = part.split("=", 1)
        key = key.strip().lower()
        if not key:
            continue
        try:
            secs = float(val.strip())
        except ValueError:
            continue
        overrides.append((key, secs))
    return overrides


def resolve_tool_timeout(tool_name: str) -> float | None:
    """返回指定工具名的硬超时秒数；默认无上限时返回 None。

    优先级：
    1. 环境变量 `TRADE_TOOL_TIMEOUTS`（精确匹配优先，其次前缀/子串匹配；<=0 表示关闭）；
    2. `trade/tool_timeouts.toml` 分类规则（不区分大小写子串匹配）；
    3. 未命中返回 None。
    """
    name = (tool_name or "").strip().lower()
    if not name:
        return None

    overrides = _parse_env_overrides()
    # 先精确匹配环境变量覆盖
    for key, secs in overrides:
        if name == key:
            return secs if secs > 0 else None
    # 再前缀/子串匹配环境变量覆盖
    for key, secs in overrides:
        if key in name:
            return secs if secs > 0 else None

    for pat, secs in _load_config_rules():
        if pat in name:
            return secs
    return None
