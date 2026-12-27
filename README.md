# Research Workspace（科研工作站）

[![MIT License](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**opentest-V0.1** · Windows 10（1903 或更新）/ Windows 11 x64

科研工作站是面向个人的本地科研与生活管理桌面应用。它涵盖任务日历与提醒、科研项目与实验记录、科研资产、成果与投稿、导师沟通、成长目标、个人与科研双账本、月度和年度复盘，以及文献导入、DOI 检查、PDF 阅读、批注、笔记和翻译。工作区还提供搜索、存档切换、备份恢复及可选 AI 助手。

## 安装

从 [GitHub Releases](https://github.com/xukongdadid/Research-Workspace/releases) 获取 Windows x64 安装程序，或解压独立运行包并启动 DWS.exe。程序文件与个人存档分开，卸载会保留存档。默认数据目录为 %APPDATA%\YouthResearch，多存档目录为 %APPDATA%\YouthResearchProfiles。升级前建议使用应用内备份功能。

百度翻译和 AI 服务采用自备密钥（BYOK）。在设置中分别填写百度翻译 App ID 与密钥，以及所选 AI 服务商、模型及 API 密钥。凭据在本机加密保存。

## 开发与测试

准备 Python 3.12、Flutter 3.44.x 和支持 Windows 桌面构建的 Visual Studio C++ 工具链。在仓库根目录执行以下 PowerShell 命令。

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pip install -e .
$env:DWS_TEST_PYTHON = (Get-Command python).Source
$env:YOUTH_RESEARCH_PYTHON = $env:DWS_TEST_PYTHON
python -m pytest tests/
Push-Location flutter_ui
flutter pub get
flutter analyze lib test
flutter test
Pop-Location
```

## Windows 打包

配置 FLUTTER_ROOT 指向 Flutter SDK，并安装 Inno Setup。flutter_ui/build_windows.ps1 使用目录 junction 为 Windows 构建提供短路径。在仓库根目录执行以下命令。

```powershell
.\flutter_ui\build_windows.ps1 -Mode release
.\scripts\build_release.ps1
.\scripts\build_installer.ps1
```

发布脚本在 dist 中生成 opentest-V0.1-windows-x64.zip 和 opentest-V0.1-Windows-x64-Setup.exe。

项目源码采用 [MIT 许可](LICENSE)。第三方组件及其分发条款见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
