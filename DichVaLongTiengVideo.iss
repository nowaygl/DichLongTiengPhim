; Dịch và Lồng tiếng Video v2.0 - Cấu hình Inno Setup 6
#define MyAppName "Dịch và Lồng tiếng Video"
#define MyAppVersion "2.0.0"
#define MyAppPublisher "Dịch và Lồng tiếng Video"
#define MyAppExeName "DichVaLongTiengVideo.exe"

[Setup]
AppId={{9B7D4E31-6A2C-4F8B-8D1E-3C5A7F2E9B02}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={localappdata}\Programs\DichVaLongTiengVideo
DefaultGroupName={#MyAppName}
PrivilegesRequired=lowest
DisableWelcomePage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
OutputDir=installer_out
OutputBaseFilename=DichVaLongTiengVideo_Setup
SetupIconFile=assets\app_icon.ico
Compression=lzma2/fast
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
UninstallDisplayIcon={app}\{#MyAppExeName}

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Tạo biểu tượng Dịch và Lồng tiếng Video ngoài màn hình Desktop"; GroupDescription: "Tùy chọn thêm:"

[Files]
Source: "dist\DichVaLongTiengVideo\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion
Source: "dist\DichVaLongTiengVideo\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; IconFilename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Mở ngay {#MyAppName} sau khi cài xong"; Flags: nowait postinstall skipifsilent
