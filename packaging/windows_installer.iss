; Compile with Inno Setup 7 (ISCC.exe). No user archives are bundled or removed.
#ifndef PayloadDir
  #define PayloadDir SourcePath + "..\dist\opentest-V0.1-windows-x64"
#endif
#ifndef InstallerOutput
  #define InstallerOutput SourcePath + "..\dist"
#endif
#if !FileExists(PayloadDir + "\DWS.exe")
  #error "Build the standalone Windows release before compiling this installer."
#endif
#if !FileExists(PayloadDir + "\backend\DWSBackend.exe")
  #error "The standalone backend is missing from PayloadDir."
#endif

[Setup]
AppId={{6E4E747C-6C55-450C-BD5A-FC51D181204D}
AppName=科研工作站
AppVersion=0.1.0
AppVerName=科研工作站 opentest-V0.1
VersionInfoVersion=0.1.0.0
VersionInfoProductName=科研工作站 opentest-V0.1
VersionInfoDescription=科研工作站 Windows 安装程序
DefaultDirName={localappdata}\Programs\ResearchWorkspace
DefaultGroupName=科研工作站
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
MinVersion=10.0.18362
OutputDir={#InstallerOutput}
OutputBaseFilename=opentest-V0.1-Windows-x64-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\DWS.exe
SetupIconFile=..\src\youth_research\resources\icons\app.ico
InfoBeforeFile=installer-info.txt
CloseApplications=yes
RestartApplications=no
AllowNoIcons=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
english.BeveledLabel=科研工作站 开源版
english.WelcomeLabel1=欢迎安装 科研工作站
english.WelcomeLabel2=即将安装 opentest-V0.1。%n%n无需另行安装 Python 或 Flutter。个人存档与程序文件分开保存，卸载程序不会删除个人存档。%n%n点击“下一步”继续。
english.ButtonBack=< 上一步
english.ButtonNext=下一步 >
english.ButtonInstall=安装
english.ButtonFinish=完成
english.ButtonCancel=取消
english.SelectDirLabel3=请选择 科研工作站 的安装位置。
english.SelectTasksLabel2=请选择需要添加的快捷方式。
english.FinishedHeadingLabel=科研工作站 安装完成
english.FinishedLabel=已安装 opentest-V0.1。可以通过开始菜单启动软件。

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"; GroupDescription: "快捷方式："

[Files]
Source: "{#PayloadDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.db,*.db-*,*.sqlite,*.sqlite-*,*.dpapi,profile-manifest.json,*.log,.env"

[Icons]
Name: "{group}\科研工作站"; Filename: "{app}\DWS.exe"; WorkingDir: "{app}"
Name: "{group}\卸载 科研工作站"; Filename: "{uninstallexe}"
Name: "{autodesktop}\科研工作站"; Filename: "{app}\DWS.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{app}\DWS.exe"; Description: "启动 科研工作站"; Flags: nowait postinstall skipifsilent

; Deliberately no UninstallDelete section: AppData archives and user-created
; files must survive uninstall. Never include YouthResearch data directories.
