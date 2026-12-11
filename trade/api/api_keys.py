"""
Trade AI Assistant — API Key 配置接口。

允许用户在页面内直接填写或更新 DeepSeek / Tavily API Key，写入当前
HERMES_HOME/.env 并立即生效（无需重启，也不再依赖终端运行 hermes setup）。
读取接口只返回脱敏掩码，绝不向前端回传明文密钥。
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from trade.post_install.skills import _get_hermes_home

router = APIRouter(tags=["api-keys"])

# ==============================================================================
# 请求模型与脱敏工具
# ==============================================================================


class ApiKeysUpdate(BaseModel):
    """更新 API Key 的请求体；留空或 None 表示保持原值不变。"""

    deepseek_api_key: str | None = Field(default=None, max_length=512)
    tavily_api_key: str | None = Field(default=None, max_length=512)


def _mask_key(val: str) -> str:
    """将密钥脱敏为前缀 + 掩码 + 尾四位，避免在界面或日志中暴露明文。"""
    s = (val or "").strip()
    # 空值直接返回空串，前端据此判定为未配置
    if not s:
        return ""
    # 过短的密钥不暴露前后缀，统一掩码
    if len(s) <= 8:
        return "****"
    return f"{s[:3]}****{s[-4:]}"


def _parse_env_file(env_path: Path) -> dict[str, str]:
    """解析 .env 文件中的键值对，缺失或异常时返回空字典。"""
    result: dict[str, str] = {}
    # 文件尚不存在时按未配置处理
    if not env_path.is_file():
        return result
    try:
        content = env_path.read_text(encoding="utf-8")
    except OSError:
        return result
    for raw_line in content.splitlines():
        line = raw_line.strip()
        # 跳过空行、注释行与不含等号的无效行
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        # 仅记录非空键名
        if key:
            result[key] = val
    return result


def _upsert_env_key(env_path: Path, key_name: str, key_value: str) -> None:
    """幂等更新 .env 中的单个键值，保留其余已有配置行与注释。"""
    env_path.parent.mkdir(parents=True, exist_ok=True)
    prefix = f"{key_name}="
    new_line = f"{key_name}={key_value}"
    lines: list[str] = []
    # 文件已存在时读取全部原行以便就地替换
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8").splitlines()

    found = False
    out_lines: list[str] = []
    for line in lines:
        # 命中同名键行则原地替换，保持原位置
        if line.lstrip().startswith(prefix):
            out_lines.append(new_line)
            found = True
        else:
            out_lines.append(line)
    # 原文件中没有该键时追加到末尾
    if not found:
        out_lines.append(new_line)

    env_path.write_text("\n".join(out_lines) + "\n", encoding="utf-8")


def _ensure_default_deepseek_config(hermes_dir: Path) -> None:
    """若 config.yaml 缺失或尚未配置 model 段，自动补写默认 deepseek-chat 配置。"""
    hermes_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = hermes_dir / "config.yaml"
    default_block = "model:\n  provider: deepseek\n  default: deepseek-chat\n"
    # 首次配置尚无 config.yaml 时直接写入默认模型配置
    if not cfg_path.is_file():
        cfg_path.write_text(default_block, encoding="utf-8")
        return
    try:
        text = cfg_path.read_text(encoding="utf-8")
    except OSError:
        return
    # 已有顶层 model: 配置时尊重用户既有模型选择，不覆盖
    has_model = any(
        line.startswith("model:") for line in text.splitlines()
    )
    if not has_model:
        sep = "" if (not text or text.endswith("\n")) else "\n"
        cfg_path.write_text(text + sep + default_block, encoding="utf-8")


def _target_hermes_dirs() -> list[Path]:
    """返回需要同步写入的 Hermes 目录列表（Windows 未设 HERMES_HOME 时双写兜底）。"""
    primary = _get_hermes_home()
    dirs = [primary]
    # Windows 默认走 %LOCALAPPDATA%\hermes，同步写 %USERPROFILE%\.hermes 保持与安装向导一致
    if os.name == "nt" and not os.environ.get("HERMES_HOME", "").strip():
        fallback = Path.home() / ".hermes"
        if fallback.resolve() != primary.resolve():
            dirs.append(fallback)
    return dirs


def _read_current_status() -> dict:
    """汇总当前 API Key 脱敏状态与已配置模型信息。"""
    hermes_dir = _get_hermes_home()
    env_path = hermes_dir / ".env"
    env_map = _parse_env_file(env_path)

    # 优先读取 .env 文件，缺失时兜底读取当前进程环境变量
    ds_val = env_map.get("DEEPSEEK_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
    tv_val = env_map.get("TAVILY_API_KEY") or os.environ.get("TAVILY_API_KEY", "")

    provider = ""
    model = ""
    try:
        from trade.hermes_compat import current_model_config

        provider, model = current_model_config()
    except Exception:
        provider, model = "", ""

    return {
        "deepseek_configured": bool(ds_val.strip()),
        "deepseek_masked": _mask_key(ds_val),
        "tavily_configured": bool(tv_val.strip()),
        "tavily_masked": _mask_key(tv_val),
        "provider": provider or "",
        "model": model or "",
    }


# ==============================================================================
# API 路由
# ==============================================================================


@router.get("/api-keys")
def get_api_keys() -> dict:
    """获取当前 API Key 配置状态（仅返回脱敏掩码，不返回明文）。"""
    return _read_current_status()


def _collect_save_warnings(ds_raw: str, tv_raw: str, current_provider: str) -> list[str]:
    """对输入密钥做弱格式提示，并在当前模型非 DeepSeek 时告知不会自动切换。"""
    warnings: list[str] = []
    # DeepSeek Key 常见前缀为 sk-，不符或含空白时提示用户核对（不硬拦截以兼容中转代理 Key）
    if ds_raw and (any(ch.isspace() for ch in ds_raw) or not ds_raw.startswith("sk-")):
        warnings.append("DeepSeek API Key 格式看起来不太常见（通常以 sk- 开头且不含空格），请确认未粘贴出错。")
    # Tavily Key 常见前缀为 tvly-
    if tv_raw and (any(ch.isspace() for ch in tv_raw) or not tv_raw.startswith("tvly-")):
        warnings.append("Tavily API Key 格式看起来不太常见（通常以 tvly- 开头且不含空格），请确认未粘贴出错。")
    # 已配置其他 Provider 时，本接口不会覆盖用户现有模型设置，须明确告知
    if ds_raw and current_provider and current_provider.lower() != "deepseek":
        warnings.append(
            f"当前配置的模型 Provider 为 {current_provider}，保存 DeepSeek Key 不会自动切换已有 Provider。"
        )
    return warnings


@router.post("/api-keys")
def save_api_keys(payload: ApiKeysUpdate) -> dict:
    """保存 DeepSeek / Tavily API Key 到 .env 并写入当前进程环境变量，返回核验结果。"""
    ds_raw = (payload.deepseek_api_key or "").strip()
    tv_raw = (payload.tavily_api_key or "").strip()

    # 禁止换行符，防止注入额外环境变量行
    if ("\n" in ds_raw or "\r" in ds_raw) or ("\n" in tv_raw or "\r" in tv_raw):
        raise HTTPException(status_code=400, detail="API Key 不能包含换行符")

    # 两项都未填写时拒绝空提交，避免误以为保存成功
    if not ds_raw and not tv_raw:
        raise HTTPException(status_code=400, detail="请至少填写一项 API Key")

    for hdir in _target_hermes_dirs():
        env_path = hdir / ".env"
        # 填写了 DeepSeek Key 时更新 .env 并确保默认模型配置就绪
        if ds_raw:
            _upsert_env_key(env_path, "DEEPSEEK_API_KEY", ds_raw)
            _ensure_default_deepseek_config(hdir)
        # 填写了 Tavily Key 时更新 .env
        if tv_raw:
            _upsert_env_key(env_path, "TAVILY_API_KEY", tv_raw)

    # 同步刷新当前进程环境变量，无需重启 Trade 即可直接对话/联网搜索
    if ds_raw:
        os.environ["DEEPSEEK_API_KEY"] = ds_raw
    if tv_raw:
        os.environ["TAVILY_API_KEY"] = tv_raw

    status = _read_current_status()
    warnings = _collect_save_warnings(ds_raw, tv_raw, status.get("provider", ""))

    # 保存后做一次轻量配置复核，只有复核通过才向前端标明 effective=True
    effective = True
    if ds_raw:
        try:
            from trade.helpers import check_provider

            post_err = check_provider()
            if post_err:
                effective = False
                warnings.append(post_err)
        except Exception:
            effective = False

    status["warnings"] = warnings
    status["effective"] = effective
    return status
