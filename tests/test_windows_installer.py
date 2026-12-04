"""Windows Inno Setup 安装器、构建脚本与 CI 出包流水线契约测试（工单 20261203 批二）。"""

from __future__ import annotations

from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestInnoSetupContract:
    """验证 installer/smart-trade-ai.iss 满足拍板口径与数据保护硬约束。"""

    def _read_iss(self) -> str:
        path = REPO_ROOT / "installer" / "smart-trade-ai.iss"
        assert path.is_file(), "缺少 Inno Setup 脚本 installer/smart-trade-ai.iss"
        return path.read_text(encoding="utf-8")

    def test_fixed_dir_shortcuts_and_versioned_output(self):
        """固定安装目录（trade\\app）、无终端 GUI 快捷方式、产物名带版本号、卸载入口齐全。"""
        iss = self._read_iss()
        assert "DefaultDirName={localappdata}\\trade\\app" in iss
        assert "DisableDirPage=yes" in iss
        assert "UsePreviousAppDir=yes" in iss
        assert "OutputBaseFilename=SmartTradeAI-Setup-{#AppVersion}-win64" in iss
        assert "{autodesktop}\\{#AppName}" in iss
        assert "{autoprograms}\\{#AppName}\\{#AppName}" in iss
        assert "{uninstallexe}" in iss
        # 安装向导必须提供 DeepSeek / Tavily API Key 输入页
        assert "CreateInputQueryPage" in iss
        assert "DEEPSEEK_API_KEY" in iss
        assert "TAVILY_API_KEY" in iss
        # 必须直指 GUI 主程序，不能经 cmd/powershell 壳启动（仅检查非注释指令行）
        active_lines = "\n".join(
            ln for ln in iss.splitlines() if not ln.lstrip().startswith((";", "//"))
        ).lower()
        assert 'Filename: "{app}\\{#AppExeName}"' in iss
        assert "cmd.exe" not in active_lines
        assert "powershell" not in active_lines

    def test_offline_install_and_uninstall_preserves_user_data_by_default(self):
        """安装不联网、不下载组件；卸载默认保留 ~/.trade 与 ~/.hermes 数据。"""
        iss = self._read_iss()
        # 安装器脚本不得包含联网下载指令
        assert "http://" not in iss.lower()
        assert "https://" not in iss.lower()
        # 卸载默认保留数据（静默卸载跳过删除，交互弹窗默认按钮为否 MB_DEFBUTTON2）
        assert "CurUninstallStepChanged" in iss
        assert "UninstallSilent" in iss
        assert "MB_DEFBUTTON2" in iss
        assert ".trade" in iss
        assert ".hermes" in iss

    def test_unsigned_readme_bundled_and_displayed(self):
        """随包附带安装说明并在安装末页展示 Smart App Control 处理指引。"""
        iss = self._read_iss()
        assert "InfoAfterFile=INSTALL_README.txt" in iss
        readme = (REPO_ROOT / "installer" / "INSTALL_README.txt").read_text(encoding="utf-8")
        assert "Smart App Control" in readme
        assert "SmartScreen" in readme
        assert ".trade" in readme
        assert ".hermes" in readme


class TestBuildScriptAndWorkflowContract:
    """验证 scripts/build.ps1、pyinstaller.spec 与 GitHub Actions 出包配置自洽。"""

    def test_build_ps1_covers_snapshot_pyinstaller_and_iscc(self):
        """build.ps1 串联快照裁剪、PyInstaller onedir、Inno Setup 与 A6 指标落盘。"""
        ps1 = (REPO_ROOT / "scripts" / "build.ps1").read_text(encoding="utf-8")
        assert "prepare_hermes_snapshot.py" in ps1
        assert "pyinstaller.spec" in ps1
        assert "TRADE_REQUIRE_HERMES_SNAPSHOT" in ps1
        assert "smart-trade-ai.iss" in ps1
        assert "SmartTradeAI-Setup-" in ps1
        assert "build-metrics.json" in ps1

    def test_pyinstaller_spec_onedir_no_upx_no_console(self):
        """spec 必须为 onedir（COLLECT）、关 UPX、无控制台窗口、入口 tradewin.py。"""
        spec = (REPO_ROOT / "pyinstaller.spec").read_text(encoding="utf-8")
        assert "tradewin.py" in spec
        assert "exclude_binaries=True" in spec
        assert "COLLECT(" in spec
        assert "upx=False" in spec
        assert "upx=True" not in spec
        assert "console=False" in spec

    def test_build_windows_workflow_valid_yaml(self):
        """build-windows.yml 语法合法、跑在 windows-latest、使用 Python 3.14 并上传安装包。"""
        wf_path = REPO_ROOT / ".github" / "workflows" / "build-windows.yml"
        assert wf_path.is_file()
        data = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        assert isinstance(data, dict)
        job = data["jobs"]["build-windows"]
        assert job["runs-on"] == "windows-latest"
        raw = wf_path.read_text(encoding="utf-8")
        assert 'python-version: "3.14"' in raw
        assert "scripts/build.ps1" in raw
        assert "SmartTradeAI-Setup-*-win64.exe" in raw

    def test_gitignore_excludes_build_artifacts(self):
        """构建产物目录（dist/、build/）必须在 .gitignore 中排除，不进 git。"""
        gi = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        stripped = {line.strip() for line in gi}
        assert "dist/" in stripped
        assert "build/" in stripped
