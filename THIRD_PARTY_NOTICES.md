# 第三方组件

Research Workspace 项目源码采用 [MIT 许可](LICENSE)。第三方组件保留各自的许可。源码库的许可文本位于 packaging/licenses，Windows 发布包中对应目录为 licenses。

- Flutter / Dart 及插件的版本见 flutter_ui/pubspec.lock。发布包内的 data/flutter_assets/NOTICES.Z 包含 Flutter 生成的依赖通知。
- pdfrx、pdfrx_engine、pdfium_dart 和 pdfium_flutter 采用 MIT 许可。随包提供 pdfrx-LICENSE.txt。
- 随包提供的 pdfium.dll 来自 Chromium PDFium 7811。随包的 PDFium-LICENSE.txt 提供 BSD-3-Clause 声明及 Apache-2.0 条款。[PDFium 上游许可](https://pdfium.googlesource.com/pdfium/+/refs/heads/chromium/7811/LICENSE)
- Python 3.12 采用 PSF 许可，见 Python-LICENSE.txt。
- PySide6、Shiboken6 和 Qt 6.11.1 以 LGPL-3.0-only 条款分发。Qt DLL 保持动态链接并独立于应用，用户可替换 ABI 兼容的 DLL。对应版本源码可从以下上游入口取得，许可原文和包元数据随包提供。
  - [Qt 源码](https://download.qt.io/archive/qt/6.11/6.11.1/submodules/)
  - [PySide6 与 Shiboken6 源码](https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.11.1)
- PyInstaller 6.21.0 采用 GPL-2.0-or-later，并附 Bootloader Exception，见 PyInstaller-COPYING.txt。
- pypdf 6.18.1 和 bibtexparser 1.4.4 采用 BSD-3-Clause。
- rispy 0.10.0 和 pyparsing 3.3.2 采用 MIT 许可。
- Microsoft Visual C++ Redistributable 的 x64 DLL 按 Microsoft Visual Studio 适用的再发行条款分发。
