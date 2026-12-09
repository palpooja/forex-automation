; Inno Setup script - built by build_exe.ps1:  ISCC /DAppVersion=x.y.z build\installer.iss
#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{6B0F4E1C-3F7A-4C55-9A61-0F0E7C1D2A45}
AppName=Forex Automation
AppVersion={#AppVersion}
AppPublisher=Forex Automation
DefaultDirName={localappdata}\Programs\ForexApp
DefaultGroupName=Forex Automation
PrivilegesRequired=lowest
DisableProgramGroupPage=yes
OutputDir=..\dist
OutputBaseFilename=ForexApp_Setup_{#AppVersion}
Compression=lzma2
SolidCompression=yes
UninstallDisplayIcon={app}\ForexApp.exe
WizardStyle=modern

[Tasks]
Name: "desktopicon"; Description: "Create a desktop shortcut"; Flags: unchecked

[Files]
Source: "..\dist\ForexApp\*"; DestDir: "{app}"; Excludes: "config\settings.toml"; Flags: recursesubdirs ignoreversion
Source: "..\dist\ForexApp\config\settings.toml"; DestDir: "{app}\config"; Flags: uninsneveruninstall

[Dirs]
Name: "{%USERPROFILE}\Documents\ForexAutomation\runs"; Flags: uninsneveruninstall

[Icons]
Name: "{group}\Forex Automation"; Filename: "{app}\ForexApp.exe"; WorkingDir: "{app}"
Name: "{group}\Forex Automation settings"; Filename: "notepad.exe"; Parameters: """{app}\config\settings.toml"""
Name: "{group}\Forex working papers"; Filename: "{%USERPROFILE}\Documents\ForexAutomation\runs"
Name: "{group}\Uninstall Forex Automation"; Filename: "{uninstallexe}"
Name: "{autodesktop}\Forex Automation"; Filename: "{app}\ForexApp.exe"; WorkingDir: "{app}"; Tasks: desktopicon
