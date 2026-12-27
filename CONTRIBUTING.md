# 贡献指南

开发环境需要 Windows 10/11 x64、Python 3.12、Flutter 3.44.x 和 Visual Studio C++ 桌面构建工具。按 [README](README.md) 安装开发依赖并配置测试使用的 Python 路径。

提交 PR 前，从仓库根目录运行 python -m pytest tests/，并从 flutter_ui 运行 flutter pub get、flutter analyze lib test 和 flutter test。说明改动目的、复现步骤和验证结果。涉及存档格式时，说明迁移和兼容性影响。示例与日志请使用脱敏数据。
