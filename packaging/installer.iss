#ifndef AppVersion
  #define AppVersion "1.2.4"
#endif

[Setup]
AppId={{8D6E7F34-5D4C-4F6B-9E8A-12B3C4D5E6F7}
AppName=boCut Studio
AppVersion={#AppVersion}
AppVerName=boCut Studio v{#AppVersion}
AppPublisher=boCut
DefaultDirName={code:GetDefaultInstallDir}
DefaultGroupName=boCut Studio
DisableProgramGroupPage=yes
LicenseFile=..\LICENSE
PrivilegesRequired=lowest
OutputDir=..\dist\installer
OutputBaseFilename=boCut-Studio-{#AppVersion}-Setup
SetupIconFile=..\assets\icon.ico
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\boCut Studio.exe
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "..\dist\boCut Studio\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build_deps\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\build_deps\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[Icons]
Name: "{group}\boCut Studio"; Filename: "{app}\boCut Studio.exe"; WorkingDir: "{app}"
Name: "{group}\Удалить boCut Studio"; Filename: "{uninstallexe}"
Name: "{autodesktop}\boCut Studio"; Filename: "{app}\boCut Studio.exe"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{tmp}\vc_redist.x64.exe"; Parameters: "/install /quiet /norestart"; StatusMsg: "Установка системных библиотек Visual C++..."; Flags: runhidden waituntilterminated; Check: NeedVCRedist
Filename: "{tmp}\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"; Parameters: "/silent /install"; StatusMsg: "Установка компонента интерфейса (WebView2)..."; Flags: runhidden waituntilterminated; Check: NeedWebView2
Filename: "{app}\boCut Studio.exe"; Description: "{cm:LaunchProgram,boCut Studio}"; Flags: nowait postinstall skipifsilent

[Code]
function NeedVCRedist: Boolean;
var
  Installed: Cardinal;
begin
  Result := not (
    RegQueryDWordValue(HKLM, 'SOFTWARE\Microsoft\VisualStudio\14.0\VC\Runtimes\x64', 'Installed', Installed)
    and (Installed = 1)
  );
end;

function NeedWebView2: Boolean;
var
  Pv: string;
begin
  Result := not (
    (RegQueryStringValue(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Pv) and (Pv <> ''))
    or (RegQueryStringValue(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Pv) and (Pv <> ''))
    or (RegQueryStringValue(HKCU, 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}', 'pv', Pv) and (Pv <> ''))
  );
end;

function IsAsciiString(const S: string): Boolean;
var
  I: Integer;
begin
  Result := True;
  for I := 1 to Length(S) do
  begin
    if Ord(S[I]) > 127 then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

function GetDefaultInstallDir(Param: string): string;
var
  LocalApp: string;
begin
  LocalApp := ExpandConstant('{localappdata}');
  if IsAsciiString(LocalApp) then
    Result := LocalApp + '\Programs\boCut Studio'
  else
    Result := 'C:\Users\Public\boCut\app';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  LocalApp: string;
  DataDirPath: string;
  MarkerFile: string;
begin
  if CurStep = ssPostInstall then
  begin
    LocalApp := ExpandConstant('{localappdata}');
    if IsAsciiString(LocalApp) then
      DataDirPath := LocalApp + '\boCut\data'
    else
      DataDirPath := 'C:\Users\Public\boCut\data';
    ForceDirectories(DataDirPath);
    MarkerFile := ExpandConstant('{app}\.bocut_data_dir');
    SaveStringToFile(MarkerFile, DataDirPath, False);
  end;
end;
