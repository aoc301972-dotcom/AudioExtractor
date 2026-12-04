; مستخرج الصوت — ملف التثبيت
[Setup]
AppId={{3C8E1F4A-6B2D-4E9A-A7C5-1D3F8B6E2A94}
AppName=مستخرج الصوت
AppVersion=1.1.0
AppPublisher=AudioExtractor
DefaultDirName={autopf}\AudioExtractor
DefaultGroupName=مستخرج الصوت
OutputDir=Output
OutputBaseFilename=AudioExtractor_Setup
SetupIconFile=icon.ico
UninstallDisplayIcon={app}\AudioExtractor.exe
Compression=lzma2
SolidCompression=yes
ArchitecturesInstallIn64BitMode=x64compatible
WizardStyle=modern
CloseApplications=force

[Languages]
Name: "arabic"; MessagesFile: "compiler:Languages\Arabic.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "dist\AudioExtractor\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\مستخرج الصوت"; Filename: "{app}\AudioExtractor.exe"
Name: "{autodesktop}\مستخرج الصوت"; Filename: "{app}\AudioExtractor.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\AudioExtractor.exe"; Description: "{cm:LaunchProgram,مستخرج الصوت}"; Flags: nowait postinstall skipifsilent
