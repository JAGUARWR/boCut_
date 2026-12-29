; Лёгкий патч-установщик обновления boCut Studio.
; Собирается рядом с полным Setup.exe и прикрепляется к GitHub Release.
; Использует тот же AppId и папку установки, что и installer.iss, поэтому
; ставится поверх уже установленной версии и сохраняет пользовательские данные.
;
; В патч НЕ входят тяжёлые статические файлы (модели, ffmpeg/ffprobe, deno):
; они уже лежат у пользователя и не должны перекачиваться при каждом
; обновлении. yt-dlp.exe, наоборот, входит в патч: YouTube часто ломает
; старые сборки (403 Forbidden), и обновление должно приносить свежий
; yt-dlp.exe. Полный Setup.exe по-прежнему содержит всё необходимое.

#ifndef AppVersion
  #define AppVersion "1.9.4"
#endif
#ifndef AppVersionNumeric
  #define AppVersionNumeric "1.9.4.0"
#endif
#ifndef AppSourceDir
  #define AppSourceDir AddBackslash(SourcePath) + "..\dist\boCut Studio"
#endif
#ifndef AppOutputDir
  #define AppOutputDir "..\dist\installer"
#endif
#ifndef AppOutputName
  #define AppOutputName "boCut-Studio-" + AppVersion + "-Update"
#endif
#ifndef AppExeName
  #define AppExeName "boCut Studio.exe"
#endif

#define WebRoot AddBackslash(AppSourceDir) + "_internal\studio\web\dist\"
#if !FileExists(WebRoot + "index.html") || !FileExists(WebRoot + ".vite\manifest.json")
  #error "Missing Studio index.html or Vite manifest in the frozen application"
#endif

; Встроенный HyperFrames runtime обновляется вместе с приложением.
#ifndef HyperframesDir
  #define HyperframesDir AddBackslash(SourcePath) + "..\build_hyperframes\tools\hyperframes"
#endif
#if !FileExists(AddBackslash(HyperframesDir) + ".bocut_hyperframes.json") || !FileExists(AddBackslash(HyperframesDir) + "node\node.exe")
  #error "Missing prepared HyperFrames bundle (run scripts/prepare_hyperframes_bundle.py)"
#endif

[Setup]
; Тот же AppId, что и в installer.iss: обновление ставится поверх и не создаёт
; вторую копию приложения.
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
DisableDirPage=auto
AppMutex=boCutStudioAppMutex
LicenseFile=..\LICENSE
PrivilegesRequired=lowest
OutputDir={#AppOutputDir}
OutputBaseFilename={#AppOutputName}
SetupIconFile=..\assets\icon.ico
Compression=lzma2/normal
; В патче нет *.bin (модели исключены), поэтому solid-блок безопасен.
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExeName}
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
; Установщик сам закрывает запущенное приложение и перезапускает его после
; обновления (те же флаги передаёт core/updater.py при /SILENT-запуске).
CloseApplications=force
CloseApplicationsFilter=*.exe
RestartApplications=yes

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
; Код приложения, Python-зависимости и studio/web/dist — всё, кроме тяжёлых
; статических файлов. Исключённые файлы остаются от предыдущей установки.
Source: "{#AppSourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs; Excludes: "_internal\models\*,_internal\bin\ffmpeg.exe,_internal\bin\ffprobe.exe,_internal\bin\deno.exe,*.bin"
; Встроенный HyperFrames runtime ставится/обновляется у всех пользователей.
Source: "{#HyperframesDir}\*"; DestDir: "{app}\tools\hyperframes"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Чистим устаревшие файлы ядра и фронтенда, но НЕ трогаем
; пользовательские .env, projects, models и скачанные бинарники.
; Важно: {app}\_internal\studio удаляется и тут же заново ставится
; рекурсивным правилом [Files] вместе с _internal\studio\web\dist.
; Устаревший верхнеуровневый {app}\studio\web\dist не удаляем: этот
; установщик его не переустанавливает (PyInstaller кладёт dist в _internal).
Type: filesandordirs; Name: "{app}\_internal\core"
Type: filesandordirs; Name: "{app}\_internal\studio"
Type: filesandordirs; Name: "{app}\_internal\bot"
Type: filesandordirs; Name: "{app}\_internal\utils"
Type: files; Name: "{app}\_internal\*.pyd"
Type: files; Name: "{app}\_internal\*.pyc"
Type: files; Name: "{app}\*.pyd"
; Старые версии встроенного HyperFrames удаляем перед копированием новых.
Type: filesandordirs; Name: "{app}\tools\hyperframes"

[Run]
Filename: "{app}\{#AppExeName}"; Description: "{cm:LaunchProgram,boCut Studio}"; Flags: nowait postinstall skipifsilent

[Code]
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

