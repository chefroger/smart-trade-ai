"""API Key 配置接口与 check_provider 提示文案回归测试。"""

from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from trade.api.api_keys import router as api_keys_router


def _build_client() -> TestClient:
    """构造仅挂载 api_keys 路由的测试客户端。"""
    app = FastAPI()
    app.include_router(api_keys_router, prefix="/api/trade")
    return TestClient(app)


def test_get_api_keys_unconfigured_returns_empty_masks(monkeypatch, tmp_path):
    """未配置任何密钥时，GET /api/trade/api-keys 返回未配置且无掩码。"""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    client = _build_client()
    resp = client.get("/api/trade/api-keys")
    assert resp.status_code == 200
    data = resp.json()
    assert data["deepseek_configured"] is False
    assert data["deepseek_masked"] == ""
    assert data["tavily_configured"] is False
    assert data["tavily_masked"] == ""


def test_save_deepseek_key_writes_env_and_default_config(monkeypatch, tmp_path):
    """保存 DeepSeek Key 时应幂等写 .env、补写默认 config.yaml、刷新进程环境且不回传明文。"""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    # 预先写入一条其它配置，验证保存时保留原有行
    env_file = tmp_path / ".env"
    env_file.write_text("# comment\nOTHER_KEY=keep_me\n", encoding="utf-8")

    client = _build_client()
    resp = client.post(
        "/api/trade/api-keys",
        json={"deepseek_api_key": "sk-1234567890abcdef", "tavily_api_key": "tvly-abcdef9999"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["deepseek_configured"] is True
    assert data["deepseek_masked"] == "sk-****cdef"
    assert "sk-1234567890abcdef" not in str(data)
    assert data["tavily_configured"] is True
    assert data["tavily_masked"] == "tvl****9999"

    # 验证 .env 保留旧行并写入新键
    env_text = env_file.read_text(encoding="utf-8")
    assert "OTHER_KEY=keep_me" in env_text
    assert "DEEPSEEK_API_KEY=sk-1234567890abcdef" in env_text
    assert "TAVILY_API_KEY=tvly-abcdef9999" in env_text

    # 验证首次安装跳过时自动补写默认 deepseek-chat 配置
    cfg_text = (tmp_path / "config.yaml").read_text(encoding="utf-8")
    assert "provider: deepseek" in cfg_text
    assert "default: deepseek-chat" in cfg_text


def test_save_api_keys_rejects_empty_and_newlines(monkeypatch, tmp_path):
    """空提交或含换行符的非法密钥应返回 400。"""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    client = _build_client()

    r_empty = client.post("/api/trade/api-keys", json={})
    assert r_empty.status_code == 400

    r_inject = client.post("/api/trade/api-keys", json={"deepseek_api_key": "sk-abc\nEVIL=1"})
    assert r_inject.status_code == 400


def test_check_provider_no_longer_tells_user_to_run_hermes_setup(monkeypatch):
    """缺模型或缺 API Key 时，check_provider() 应引导在页面配置 API Key 而非运行 hermes setup。"""
    from trade import helpers, hermes_compat

    monkeypatch.setattr(hermes_compat, "current_model_config", lambda: ("", ""))
    msg_no_model = helpers.check_provider()
    assert msg_no_model is not None
    assert "hermes setup" not in msg_no_model.lower()
    assert "API Key" in msg_no_model

    monkeypatch.setattr(hermes_compat, "current_model_config", lambda: ("deepseek", "deepseek-chat"))
    monkeypatch.setattr(hermes_compat, "provider_is_configured", lambda _p: False)
    msg_no_key = helpers.check_provider()
    assert msg_no_key is not None
    assert "hermes setup" not in msg_no_key.lower()
    assert "API Key" in msg_no_key


def test_save_deepseek_key_immediately_satisfies_check_provider(monkeypatch, tmp_path):
    """P1-2 集成：跳过安装后在页面保存 DeepSeek Key，同一进程内 check_provider() 立即返回 None。"""
    import os

    import yaml

    from trade import helpers, hermes_compat

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    # 无 Hermes 的 CI 环境里用真实读盘函数代替 hermes_cli.config.load_config
    def _read_cfg_from_disk():
        cfg_file = tmp_path / "config.yaml"
        if not cfg_file.is_file():
            return "", ""
        data = yaml.safe_load(cfg_file.read_text(encoding="utf-8")) or {}
        m = data.get("model") or {}
        return str(m.get("provider") or ""), str(m.get("default") or "")

    monkeypatch.setattr(hermes_compat, "current_model_config", _read_cfg_from_disk)
    monkeypatch.setattr(
        hermes_compat,
        "provider_is_configured",
        lambda p: bool(os.getenv("DEEPSEEK_API_KEY")) if p == "deepseek" else False,
    )

    assert helpers.check_provider() is not None

    client = _build_client()
    resp = client.post("/api/trade/api-keys", json={"deepseek_api_key": "sk-live-hotreload-9999"})
    assert resp.status_code == 200
    assert helpers.check_provider() is None


def test_check_provider_names_non_deepseek_provider(monkeypatch):
    """P2-1: 当前 Provider 非 DeepSeek 时，报错提示应指明实际 Provider 而非写死 DeepSeek。"""
    from trade import helpers, hermes_compat

    monkeypatch.setattr(hermes_compat, "current_model_config", lambda: ("openai", "gpt-4o"))
    monkeypatch.setattr(hermes_compat, "provider_is_configured", lambda _p: False)
    msg = helpers.check_provider()
    assert msg is not None
    assert "openai" in msg


def test_save_api_keys_idempotent_no_duplicate_lines(monkeypatch, tmp_path):
    """P2-4(b): 重复保存同一 Key 应就地替换，不产生重复行。"""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    client = _build_client()
    r1 = client.post("/api/trade/api-keys", json={"deepseek_api_key": "sk-first-key-1111"})
    r2 = client.post("/api/trade/api-keys", json={"deepseek_api_key": "sk-second-key-2222"})
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r2.json()["deepseek_masked"] == "sk-****2222"

    lines = (tmp_path / ".env").read_text(encoding="utf-8").splitlines()
    ds_lines = [ln for ln in lines if ln.startswith("DEEPSEEK_API_KEY=")]
    assert ds_lines == ["DEEPSEEK_API_KEY=sk-second-key-2222"]


def test_save_api_keys_warns_on_unusual_prefix(monkeypatch, tmp_path):
    """P2-2: 格式异常的 Key 应给出弱校验警告而非静默声称无误。"""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    client = _build_client()
    resp = client.post("/api/trade/api-keys", json={"deepseek_api_key": "badprefix-123456"})
    assert resp.status_code == 200
    data = resp.json()
    assert any("sk-" in w for w in data.get("warnings", []))


def test_api_keys_route_requires_session_token(monkeypatch, tmp_path):
    """P2-4(d): 挂载真实 trade.api.router 时，无 session token 返回 401，带合法 token 返回 200。"""
    from trade.api import deps
    from trade.api import router as trade_router

    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setattr(deps, "_SESSION_TOKEN", "test-session-token")

    app = FastAPI()
    app.include_router(trade_router, prefix="/api/trade")
    client = TestClient(app)
    assert client.get("/api/trade/api-keys").status_code == 401
    assert client.post("/api/trade/api-keys", json={"deepseek_api_key": "sk-123456789"}).status_code == 401
    assert client.get(
        "/api/trade/api-keys",
        headers={"X-Hermes-Session-Token": "test-session-token"},
    ).status_code == 200


def test_provider_config_error_is_subclass_and_not_retried():
    """P2-3: ProviderConfigError 是 RuntimeError 子类，且 chat.py 两处 RuntimeError 捕获均提前短路不重试。"""
    from pathlib import Path

    from trade.helpers import ProviderConfigError

    assert issubclass(ProviderConfigError, RuntimeError)
    chat_src = (Path(__file__).resolve().parent.parent / "trade" / "api" / "chat.py").read_text(
        encoding="utf-8"
    )
    assert chat_src.count("isinstance(e, ProviderConfigError)") >= 2
