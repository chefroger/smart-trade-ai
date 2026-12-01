"""企业名称归一化工具（W2 供应商去重专用）。

与制裁名单 ``trade/osint/sanctions/normalize.py`` 不同：这里只去括号后缀、
法定形式后缀和开头地名后的单个行政区划用字，绝不剥离「科技」「贸易」「实业」
等业务词，避免把不同业务主体误判为同一家公司。
"""

from __future__ import annotations

import os
import re
import tomllib
import unicodedata
from functools import lru_cache
from pathlib import Path

_BUILTIN_DATA_PATH = Path(__file__).resolve().parent / "data" / "company_name_norm.toml"

_FALLBACK_EN_SUFFIXES: tuple[str, ...] = (
    "co., ltd.", "co.,ltd.", "co. ltd.", "co ltd",
    "limited", "ltd.", "ltd",
    "inc.", "inc",
    "corp.", "corp",
    "llc", "l.l.c.", "gmbh", "plc", "co.", "co",
)
_FALLBACK_ZH_SUFFIXES: tuple[str, ...] = (
    "股份有限公司", "有限责任公司", "集团有限公司", "有限公司", "股份公司", "集团", "公司",
)
_FALLBACK_ADMIN_CHARS: tuple[str, ...] = ("省", "市", "区", "县")


def _user_override_path() -> Path:
    """返回用户可编辑的归一化规则覆盖文件路径。"""
    env_path = os.environ.get("TRADE_COMPANY_NAME_NORM_FILE", "").strip()
    # 优先显式环境变量
    if env_path:
        return Path(env_path)
    trade_home = os.environ.get("TRADE_HOME", "").strip()
    # 测试或自定义主目录走 TRADE_HOME
    if trade_home:
        return Path(trade_home) / "company_name_norm.toml"
    from trade.post_install.skills import _get_trade_home

    return _get_trade_home() / "company_name_norm.toml"


def _load_toml_safe(path: Path) -> dict | None:
    """安全读取 TOML 文件；缺失或损坏返回 None。"""
    # 文件不存在直接跳过
    if not path.is_file():
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _clean_str_list(raw: object, fallback: tuple[str, ...]) -> tuple[str, ...]:
    """清洗字符串列表，非合法非空列表时回退内置值。"""
    if not isinstance(raw, list):
        return fallback
    cleaned = tuple(str(x).strip().casefold() for x in raw if str(x).strip())
    return cleaned if cleaned else fallback


def _file_sig(path: Path | None) -> tuple[str, int, int]:
    """返回文件缓存键 (路径, mtime_ns, size)；不存在时为 (-1, -1)。"""
    # 无路径时返回空签名
    if path is None:
        return ("", -1, -1)
    try:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), -1, -1)


@lru_cache(maxsize=32)
def _load_compiled_rules_cached(
    builtin_sig: tuple[str, int, int],
    override_sig: tuple[str, int, int],
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[re.Pattern[str], ...],
    re.Pattern[str] | None,
]:
    """按文件签名缓存归一化规则与预编译正则，避免循环去重重复读盘与编译。"""
    base_raw = _load_toml_safe(Path(builtin_sig[0])) if builtin_sig[0] else None
    base_norm = (base_raw or {}).get("norm") if isinstance(base_raw, dict) else None

    en_suf = _clean_str_list(
        base_norm.get("en_suffixes") if isinstance(base_norm, dict) else None,
        _FALLBACK_EN_SUFFIXES,
    )
    zh_suf = _clean_str_list(
        base_norm.get("zh_suffixes") if isinstance(base_norm, dict) else None,
        _FALLBACK_ZH_SUFFIXES,
    )
    admin_chars = _clean_str_list(
        base_norm.get("admin_chars") if isinstance(base_norm, dict) else None,
        _FALLBACK_ADMIN_CHARS,
    )

    # 叠加用户覆盖文件（[norm] 整段或单键覆盖；损坏时静默回退）
    user_raw = _load_toml_safe(Path(override_sig[0])) if override_sig[0] else None
    if isinstance(user_raw, dict) and isinstance(user_raw.get("norm"), dict):
        u_norm = user_raw["norm"]
        if "en_suffixes" in u_norm:
            en_suf = _clean_str_list(u_norm.get("en_suffixes"), en_suf)
        if "zh_suffixes" in u_norm:
            zh_suf = _clean_str_list(u_norm.get("zh_suffixes"), zh_suf)
        if "admin_chars" in u_norm:
            admin_chars = _clean_str_list(u_norm.get("admin_chars"), admin_chars)

    # 按长度降序排列后缀，确保长后缀优先匹配并预编译正则
    en_sorted = tuple(sorted(en_suf, key=len, reverse=True))
    zh_sorted = tuple(sorted(zh_suf, key=len, reverse=True))
    en_patterns = tuple(
        re.compile(rf"(?:[\s,]+|\b){re.escape(suf)}[\s,.]*$")
        for suf in en_sorted
    )
    admin_re = None
    if admin_chars:
        chars_cls = "".join(re.escape(c) for c in admin_chars)
        admin_re = re.compile(
            rf"^([\u4e00-\u9fff]{{2,4}}?)[{chars_cls}](?=[\u4e00-\u9fff a-z0-9])"
        )
    return en_sorted, zh_sorted, admin_chars, en_patterns, admin_re


def _load_compiled_rules(
    *,
    builtin_path: Path | None = None,
    override_path: Path | None = None,
):
    """计算配置文件签名并命中规则缓存。"""
    b_path = builtin_path or _BUILTIN_DATA_PATH
    u_path = override_path if override_path is not None else _user_override_path()
    return _load_compiled_rules_cached(_file_sig(b_path), _file_sig(u_path))


def load_norm_rules(
    *,
    builtin_path: Path | None = None,
    override_path: Path | None = None,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """加载 (en_suffixes, zh_suffixes, admin_chars)，异常自动回退内置默认。"""
    en_sorted, zh_sorted, admin_chars, _en_patterns, _admin_re = _load_compiled_rules(
        builtin_path=builtin_path,
        override_path=override_path,
    )
    return en_sorted, zh_sorted, admin_chars


_TRAILING_PARENS_RE = re.compile(r"(?:\s*[（(][^()（）]*[）)])+\s*$")


def normalize_company_key(
    name: object,
    *,
    builtin_path: Path | None = None,
    override_path: Path | None = None,
) -> str:
    """将企业名称归一化为去重键（NFKC、去尾括号、去法定后缀、去首地名行政字、小写）。"""
    raw = str(name or "").strip()
    if not raw:
        return ""

    # 1) NFKC 统一全角/半角并压缩空白
    text = unicodedata.normalize("NFKC", raw)
    text = re.sub(r"\s+", " ", text).strip()

    # 2) 去掉名称末尾括号段（NFKC 后全角括号仍是全角或半角，一并处理）
    text = _TRAILING_PARENS_RE.sub("", text).strip()
    text = text.casefold()

    _en_suf, zh_suf, _admin_chars, en_patterns, admin_re = _load_compiled_rules(
        builtin_path=builtin_path,
        override_path=override_path,
    )

    # 3) 循环剥离末尾法定形式后缀（英文按预编译词边界正则，中文直接匹配末尾）
    changed = True
    while changed and text:
        changed = False
        for suf in zh_suf:
            if text.endswith(suf) and len(text) > len(suf):
                text = text[: -len(suf)].strip()
                changed = True
                break
        if changed:
            continue
        for pat in en_patterns:
            new_text = pat.sub("", text).strip(" ,.")
            if new_text and new_text != text:
                text = new_text
                changed = True
                break

    # 4) 去掉开头地名后紧跟的单个行政区划用字（如「宁波市XX」→「宁波XX」）
    if admin_re is not None:
        text = admin_re.sub(r"\1", text)

    return re.sub(r"\s+", " ", text).strip()
