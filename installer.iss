; 直播同传 的安装包脚本（Inno Setup）。由 GitHub Actions 自动编译。
; 装到当前用户自己的目录，不需要管理员权限，所以软件内更新时可以直接覆盖安装。

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{8F3C1E2A-5B7D-4C9E-A1F4-6D2B9E7C3A10}
AppName=直播同传
AppVersion={#AppVersion}
AppVerName=直播同传 {#AppVersion}
AppPublisher=LiveTranslator
DefaultDirName={autopf}\LiveTranslator
DefaultGroupName=直播同传
DisableProgramGroupPage=yes
DisableDirPage=auto
PrivilegesRequired=lowest
OutputDir=.
OutputBaseFilename=LiveTranslator-Setup
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayName=直播同传
UninstallDisplayIcon={app}\LiveTranslator.exe
CloseApplications=yes
RestartApplications=no
ArchitecturesAllowed=x64
ArchitecturesInstallIn64BitMode=x64

[Languages]
#ifexist "ChineseSimplified.isl"
Name: "chinesesimplified"; MessagesFile: "ChineseSimplified.isl"
#else
Name: "english"; MessagesFile: "compiler:Default.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "创建桌面快捷方式"

[InstallDelete]
; 覆盖安装前先清掉旧版本的程序文件，避免新旧文件混在一起。设置和日志不在这里，不受影响。
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "dist\LiveTranslator\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\直播同传"; Filename: "{app}\LiveTranslator.exe"
Name: "{group}\卸载直播同传"; Filename: "{uninstallexe}"
Name: "{autodesktop}\直播同传"; Filename: "{app}\LiveTranslator.exe"; Tasks: desktopicon

[Run]
; 手动安装：最后一页可以勾选"运行"
Filename: "{app}\LiveTranslator.exe"; Description: "运行 直播同传"; Flags: nowait postinstall skipifsilent
; 软件内更新：装完自动重新打开
Filename: "{app}\LiveTranslator.exe"; Flags: nowait; Check: WantsRelaunch

[Code]
function WantsRelaunch: Boolean;
begin
  Result := ExpandConstant('{param:RELAUNCH|0}') = '1';
end;
