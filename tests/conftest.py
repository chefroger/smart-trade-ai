"""
测试全局配置 — 必须在任何 trade 模块 import 之前执行。

设置 TRADE_HOME 环境变量，防止 _setup_work_directory 和 _get_trade_home 触碰真实桌面。
"""
import atexit
import os
import shutil
import tempfile
from pathlib import Path

import pytest

# 在第 0 步：在所有 import 之前**强制**设置 TRADE_HOME
# 这样 trade.company 模块级别的 TRADE_HOME 常量就会指向临时路径。
# 2026-11-23 审计：此前只在未设置时兜底，调用者把 TRADE_HOME 指到
# ~/.trade 时整批用例会触碰真实数据（实测 66 failed / 90 errors）。
_TRADE_TEST_DIR = Path(tempfile.mkdtemp(prefix="trade-test-"))
os.environ["TRADE_HOME"] = str(_TRADE_TEST_DIR)

# 硬断言：测试目录绝不能落在真实用户数据目录下
_real_trade = (Path.home() / ".trade").resolve()
assert _TRADE_TEST_DIR.resolve() != _real_trade, (
    "TRADE_HOME 指向真实 ~/.trade，测试会污染用户数据"
)

# 同样必须在 import 之前设置 HERMES_HOME：cron / license / skill_router / memory
# 都在 import 期按它解析目录，且 Trade 会**写入** ~/.hermes（skills、memories/MEMORY.md）。
# 不隔离的后果真实发生过：测试里的 install_skills() 覆盖了真实的 ~/.hermes/skills。
# W11：无条件指向 mkdtemp —— 只尊重外部传入的值会让调用者误指真实 ~/.hermes。
_HERMES_TEST_DIR = Path(tempfile.mkdtemp(prefix="trade-test-hermes-"))
os.environ["HERMES_HOME"] = str(_HERMES_TEST_DIR)
_real_hermes = (Path.home() / ".hermes").resolve()
assert _HERMES_TEST_DIR.resolve() != _real_hermes, (
    "HERMES_HOME 指向真实 ~/.hermes，测试会覆盖用户技能/记忆"
)


def _cleanup_temp_dirs() -> None:
    """会话结束清理两个临时目录（W11：此前每次 pytest 残留 2 个目录）。"""
    for path in (_TRADE_TEST_DIR, _HERMES_TEST_DIR):
        shutil.rmtree(path, ignore_errors=True)


atexit.register(_cleanup_temp_dirs)


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001 —— pytest 钩子签名固定
    """pytest 正常/异常退出都清理。"""
    _cleanup_temp_dirs()

# 制裁名单后台刷新默认关闭：测试进程会活过 60 秒，一旦触发就会去打官方
# 名单（几十 MB × 6），既慢又不可靠。需要刷新的测试显式调用 refresh_all()。
os.environ.setdefault("TRADE_SANCTIONS_REFRESH", "off")


@pytest.fixture(autouse=True)
def _isolate_process_globals():
    """快照/清空测试会改动的进程级全局状态。

    涉及两类：
    1. trade.api.deps 的 session token 与公司绑定 —— 测试里 set_session_token() 后
       不会自动复位，后续用例会跑在「锁已被打开」的污染状态里（快照后恢复）。
    2. trade.api.chat 的限流计数器与 skill 缓存 —— 每个测试都用全新的临时库，
       公司 id 都从 1 开始，于是不同测试文件的请求会累加到同一把限流计数器上，
       达到 20 次/分钟即抛 429（清空，让每个用例从干净的窗口开始）。

    注意：这里用 sys.modules 查询而**不是** import —— 在 fixture 里 import
    trade.api.deps 会让它被提前加载、改变其它测试的模块导入顺序
    （曾因此打乱一组依赖真实 DB 的用例）。
    """
    import sys as _sys

    deps = _sys.modules.get("trade.api.deps")
    chat = _sys.modules.get("trade.api.chat")
    db = _sys.modules.get("trade.database")
    # 未加载的模块不碰：保持「fixture 不引入额外 import」这条原则
    _deps_state = (
        (deps._SESSION_TOKEN, dict(deps._ACTIVE_COMPANY)) if deps is not None else None
    )
    # 防止用例直接赋值 _get_db_path 后未恢复，污染后续文件（见 test_chat_smoke 事故）
    _db_path_fn = db._get_db_path if db is not None else None

    yield

    if _deps_state is not None:
        token, bindings = _deps_state
        deps._SESSION_TOKEN = token
        deps._ACTIVE_COMPANY.clear()
        deps._ACTIVE_COMPANY.update(bindings)
    if chat is not None:
        chat._chat_timestamps.clear()
        chat._last_skill_per_company.clear()
    if db is not None and _db_path_fn is not None:
        db._get_db_path = _db_path_fn
    # 清理 memory_curation 的内存与磁盘熔断/配额状态，防止跨用例污染（C12 落盘后新增）
    mc = _sys.modules.get("trade.memory_curation")
    if mc is not None:
        with mc._BREAKER_LOCK:
            mc._WATERMARK_FAIL_SKIP.clear()
            mc._EMAIL_WATERMARK_FAIL_SKIP.clear()
            mc._DAILY_EMAIL_CALLS.clear()
            mc._DAILY_EMAIL_CAP_SKIPS.clear()
            mc._BREAKER_TOTAL_TRIPS = 0
            mc._BREAKER_LOADED_PATH = ""
    breaker_file = _TRADE_TEST_DIR / "data" / "curation_breakers.json"
    if breaker_file.exists():
        try:
            breaker_file.unlink()
        except OSError:
            pass
