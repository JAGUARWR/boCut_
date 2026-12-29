#ifndef AppVersion
  #define AppVersion "1.9.4"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "1.9.4.0"
#endif
; Пути параметризованы, чтобы один и тот же сценарий использовался и в CI
; (PyInstaller: dist\boCut Studio), и в локальной Nuitka-сборке
; (build/build_release.py передаёт свои AppSourceDir/AppOutputDir/AppExeName).
#ifndef AppSourceDir
  #define AppSourceDir AddBackslash(SourcePath) + "..\dist\boCut Studio"
#endif
#ifndef AppOutputDir
  #define AppOutputDir "..\dist\installer"
#endif
#ifndef AppOutputName
  #define AppOutputName "boCut-Studio-" + AppVersion + "-Setup"
#endif
#ifndef AppExeName
  #define AppExeName "boCut Studio.exe"
#endif

#if DirExists(AddBackslash(AppSourceDir) + "_internal")
  #define WebRoot AddBackslash(AppSourceDir) + "_internal\studio\web\dist\"
#else
  ; Nuitka stores the frontend at the top level.
  #define WebRoot AddBackslash(AppSourceDir) + "studio\web\dist\"
#endif
#if !FileExists(WebRoot + "index.html") || !FileExists(WebRoot + ".vite\manifest.json")
  #error "Missing Studio index.html or Vite manifest in the frozen application"
#endif

; Подготовленный бандл HyperFrames (scripts/prepare_hyperframes_bundle.py):
; CI и build/build_release.py передают /DHyperframesDir=<путь>.
#ifndef HyperframesDir
  #define HyperframesDir AddBackslash(SourcePath) + "..\build_hyperframes\tools\hyperframes"
#endif
#if !FileExists(AddBackslash(HyperframesDir) + ".bocut_hyperframes.json") || !FileExists(AddBackslash(HyperframesDir) + "node\node.exe")
  #error "Missing prepared HyperFrames bundle (run scripts/prepare_hyperframes_bundle.py)"
#endif

[Setup]
AppId={{8D6E7F34-5D4C-4F6B-9E8A-12B3C4D5E6F7}
AppName=boCut Studio
AppVersion={#AppVersion}
AppVerName=boCut Studio v{#AppVersion}
VersionInfoVersion={#AppVersionNumeric}
AppPublisher=boCut
DefaultDirName={code:GetDefaultInstallDir}
UsePreviousAppDir=yes
DefaultGroupName=boCut Studio
DisableProgramGroupPage=yes
AppMutex=boCutStudioAppMutex
CloseApplications=force
CloseApplicationsFilter=*.exe
RestartApplications=yes
LicenseFile=..\LICENSE
; Установка «для себя» без UAC остаётся по умолчанию (аудит M-6): смена на admin
; сломала бы бесправную установку. Цена решения — vc_redist может не установиться,
; поэтому его код возврата проверяется в InstallVCRedist, а DLL лежат рядом с exe.
PrivilegesRequired=lowest
OutputDir={#AppOutputDir}
OutputBaseFilename={#AppOutputName}
SetupIconFile=..\assets\icon.ico
Compression=lzma2/normal
; Веса моделей (*.bin, ~480 МБ) идут с nocompression: solid-блок на них
; давал CRC «Исходный файл повреждён» на части ПК. Тяжёлые .bin исключены
; из общего правила и добавлены отдельными строками ниже.
SolidCompression=no
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
; Общее правило: исходники и ассеты, но без *.bin (они добавляются ниже,
; чтобы не упаковаться дважды и не попасть в solid-блок).
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "*.bin"
; Веса моделей: без пережатия, чтобы не ловить CRC на whisper_small\model.bin.
Source: "{#AppSourceDir}\_internal\models\*.bin"; DestDir: "{app}\_internal\models"; Flags: ignoreversion nocompression skipifsourcedoesntexist
Source: "{#AppSourceDir}\_internal\models\whisper_small\*.bin"; DestDir: "{app}\_internal\models\whisper_small"; Flags: ignoreversion nocompression skipifsourcedoesntexist
Source: "{#AppSourceDir}\_internal\models\e5_small_onnx\*.bin"; DestDir: "{app}\_internal\models\e5_small_onnx"; Flags: ignoreversion nocompression skipifsourcedoesntexist
Source: "{#AppSourceDir}\_internal\models\e5_small_onnx\onnx\*.bin"; DestDir: "{app}\_internal\models\e5_small_onnx\onnx"; Flags: ignoreversion nocompression skipifsourcedoesntexist
; Встроенный HyperFrames runtime (Node 22.19.0 + hyperframes 0.10.75 + локальный GSAP).
Source: "{#HyperframesDir}\*"; DestDir: "{app}\tools\hyperframes"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "..\build_deps\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall
Source: "..\build_deps\vc_redist.x64.exe"; DestDir: "{tmp}"; Flags: deleteafterinstall

[InstallDelete]
; При переустановке/обновлении убираем старые файлы встроенного рантайма,
; чтобы не смешивать версии node_modules (пользовательский override в
; USER_DATA_DIR/tools/hyperframes не затрагивается).
Type: filesandordirs; Name: "{app}\tools\hyperframes"

[Icons]
Name: "{group}\boCut Studio"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"
Name: "{group}\Удалить boCut Studio"; Filename: "{uninstallexe}"
Name: "{autodesktop}\boCut Studio"; Filename: "{app}\{#AppExeName}"; WorkingDir: "{app}"; Tasks: desktopicon

[Run]
Filename: "{tmp}\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"; Parameters: "/silent /install"; StatusMsg: "Установка компонента интерфейса (WebView2)..."; Flags: runhidden waituntilterminated; Check: NeedWebView2
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,boCut Studio}"; Flags: nowait postinstall skipifsilent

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

procedure InstallVCRedist;
var
  ResultCode: Integer;
  RedistPath: string;
begin
  { Аудит M-6: раньше vc_redist запускался из секции [Run] без проверки кода
    возврата, поэтому на чистой машине без прав администратора установка тихо
    падала. Теперь код возврата проверяется, а при неудаче пользователь получает
    честное предупреждение вместо «приложение не запускается». }
  if not NeedVCRedist then
    exit;
  RedistPath := ExpandConstant('{tmp}\vc_redist.x64.exe');
  if not FileExists(RedistPath) then
    exit;
  if not Exec(RedistPath, '/install /quiet /norestart', '', SW_HIDE,
              ewWaitUntilTerminated, ResultCode) then
    ResultCode := -1;
  { 0 = установлено, 3010 = установлено, нужен перезапуск,
    1638 = уже стоит более новая версия }
  if (ResultCode <> 0) and (ResultCode <> 3010) and (ResultCode <> 1638) then
  begin
    Log(Format('vc_redist.x64.exe завершился с кодом %d', [ResultCode]));
    MsgBox(
      'Не удалось автоматически установить Microsoft Visual C++ Redistributable' +
      ' (код ' + IntToStr(ResultCode) + ').' + #13#10#13#10 +
      'Обычно это происходит, если установка запущена без прав администратора.' + #13#10 +
      'Рядом с boCut Studio.exe уже лежат необходимые DLL, поэтому в большинстве' +
      ' случаев программа запустится и так.' + #13#10#13#10 +
      'Если при запуске появится ошибка про VCRUNTIME140.dll или MSVCP140.dll,' +
      ' установите «Visual C++ Redistributable 2015-2022 (x64)» вручную с сайта Microsoft.',
      mbInformation, MB_OK);
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  LocalApp: string;
  DataDirPath: string;
  MarkerFile: string;
begin
  if CurStep = ssPostInstall then
  begin
    InstallVCRedist;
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

