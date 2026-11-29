"""P2-4 README 手动升级步骤与无全局配置守卫测试。"""

from __future__ import annotations

import pathlib

SRC = [pathlib.Path("README.md"), pathlib.Path("README.en.md")]


def test_no_global_git_config_in_user_facing_text():
    """面向用户的文档与错误提示中不得教用户修改 git config --global。"""
    for p in SRC + [pathlib.Path("trade/post_install/update.py")]:
        assert "config --global" not in p.read_text(encoding="utf-8"), p


def test_manual_steps_stop_trade_first_and_use_python_m_pip():
    """README 手动升级步骤必须先完全退出 Trade、使用 stash -u 和 python -m pip，不含 setx。"""
    t = pathlib.Path("README.md").read_text(encoding="utf-8")
    sec = t[t.index("### 更新系统按钮点了没反应"):t.index("### 升级后页面样式异常")]
    assert "pip.exe install" not in sec and "/bin/pip install" not in sec
    assert "-m pip install" in sec
    assert "Get-CimInstance Win32_Process" in sec and "launchctl bootout" in sec
    assert "stash push --include-untracked" in sec
    assert "setx" not in sec.lower()
