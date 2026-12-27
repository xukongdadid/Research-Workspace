# Qt DLLs stay replaceable; stdin/stdout remain available for Flutter.
from pathlib import Path

root = Path(SPECPATH).parent
package = root / "src" / "youth_research"
a = Analysis(
    [str(package / "main.py")], pathex=[str(root / "src")],
    datas=[
        (str(package / "resources" / "icons"), "youth_research/resources/icons"),
        (str(package / "infrastructure/database/migrations/*.py"), "youth_research/infrastructure/database/migrations"),
        (str(package / "infrastructure/database/migrations/*.sql"), "youth_research/infrastructure/database/migrations"),
    ],
    hiddenimports=[
        "youth_research.infrastructure.database.sql",
        "youth_research.infrastructure.database.migrations.020_finance_account_architecture",
    ],
    # pyparsing imports unittest through its public testing helpers.
    excludes=["pytest", "tkinter"],
)
# Qt uses the Windows 10/11 system ICU ABI. Other developer tools on PATH may
# expose incompatible, version-suffixed ICU exports. Never redistribute those.
# Likewise use the OS Universal CRT/API sets, not unrelated SDK copies.
a.binaries = [entry for entry in a.binaries
              if not Path(entry[0]).name.lower().startswith(("icu", "api-ms-win-"))
              and Path(entry[0]).name.lower() != "ucrtbase.dll"]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="DWSBackend",
          console=True, debug=False, upx=False,
          icon=str(package / "resources/icons/app.ico"))
coll = COLLECT(exe, a.binaries, a.datas, name="DWSBackend", upx=False)
