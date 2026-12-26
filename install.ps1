<#
.SYNOPSIS
    Терминальный установщик boCut Studio (open-source, без Nuitka/PyInstaller).
.DESCRIPTION
    Ставит uv, Python 3.12, зависимости, бинарники (ffmpeg/yt-dlp/deno) и ярлыки.
    Работает в Windows PowerShell 5.1 и PowerShell 7. Код отдельно от данных:
    обновления (bocut update) не затирают проекты и настройки.
.PARAMETER InstallDir
    Папка программы (по умолчанию %LOCALAPPDATA%\boCut\app).
.PARAMETER DataDir
    Папка данных пользователя (по умолчанию %LOCALAPPDATA%\boCut\data).
.PARAMETER Branch
    Ветка GitHub для удалённой установки (по умолчанию main).
.PARAMETER Update
    Быстрое обновление поверх существующей установки.
.PARAMETER Uninstall
    Аккуратное удаление программы и ярлыков.
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [string]$Branch = "main",
    [switch]$Update,
    [switch]$Uninstall
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$ProgressPreference = "SilentlyContinue"
$env:PYTHONIOENCODING = "utf-8"
$env:PYTHONUTF8 = "1"

function Test-IsAsciiPath($Path) {
    if (-not $Path) { return $true }
    return ($Path -notmatch '[^\x00-\x7F]')
}

function Write-Step($msg)  { Write-Host "==> $msg" -ForegroundColor Cyan }
function Write-Ok($msg)    { Write-Host "  [OK] $msg" -ForegroundColor Green }
function Write-Warn2($msg) { Write-Host "  [!] $msg" -ForegroundColor Yellow }
function Write-Err2($msg)  { Write-Host "  [X] $msg" -ForegroundColor Red }
function Fail($msg)        { Write-Err2 $msg; exit 1 }

$UseAsciiBase = $false
if (-not (Test-IsAsciiPath $env:LOCALAPPDATA)) {
    $UseAsciiBase = $true
}

function Select-InstallBaseDir {
    param([switch]$PreferAscii)
    $drives = @()
    try {
        $drives = @(Get-CimInstance Win32_LogicalDisk -Filter "DriveType=3" -ErrorAction Stop | Where-Object { $_.DeviceID })
    } catch {
        $drives = @()
    }
    if ($drives.Count -eq 0) {
        $drives = @(Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -match '^[A-Za-z]:\\$' } | ForEach-Object {
            [PSCustomObject]@{
                DeviceID  = $_.Name + ":"
                FreeSpace = [double]($_.Free)
                Size      = [double]($_.Used + $_.Free)
            }
        })
    }

    while ($true) {
        Write-Host ""
        Write-Step "Выбор диска для установки boCut Studio"
        $idx = 1
        foreach ($d in $drives) {
            $freeGb = [math]::Round(($d.FreeSpace / 1GB), 1)
            $totGb  = [math]::Round(($d.Size / 1GB), 1)
            $warn   = if ($freeGb -lt 10) { " [мало места < 10 ГБ]" } else { "" }
            Write-Host ("  [{0}] {1}\  (Свободно: {2} ГБ из {3} ГБ){4}" -f $idx, $d.DeviceID, $freeGb, $totGb, $warn) -ForegroundColor White
            $idx++
        }
        Write-Host "  [N] Указать свой путь вручную" -ForegroundColor Gray
        $defaultIdx = 1
        for ($j = 0; $j -lt $drives.Count; $j++) {
            if (($drives[$j].FreeSpace / 1GB) -ge 10) { $defaultIdx = $j + 1; break }
        }
        $choice = Read-Host "Выберите диск [по умолчанию $defaultIdx]"
        if ([string]::IsNullOrWhiteSpace($choice)) { $choice = "$defaultIdx" }

        $chosenBase = $null
        $chosenFreeGb = $null
        if ($choice -match '^[NnНн]$') {
            $custom = Read-Host "Введите полный путь (например D:\boCut)"
            if ([string]::IsNullOrWhiteSpace($custom)) { continue }
            $chosenBase = $custom.Trim().TrimEnd('\')
            if ($chosenBase -match '^[A-Za-z]:$') { $chosenBase = Join-Path ($chosenBase + "\") "boCut" }
            $root = [System.IO.Path]::GetPathRoot($chosenBase)
            $matchDrive = $drives | Where-Object { ($_.DeviceID + "\") -ieq $root } | Select-Object -First 1
            if ($matchDrive) { $chosenFreeGb = [math]::Round(($matchDrive.FreeSpace / 1GB), 1) }
        } elseif ($choice -match '^\d+$') {
            $n = [int]$choice
            if ($n -ge 1 -and $n -le $drives.Count) {
                $sel = $drives[$n - 1]
                $chosenBase = Join-Path ($sel.DeviceID + "\") "boCut"
                $chosenFreeGb = [math]::Round(($sel.FreeSpace / 1GB), 1)
            } else {
                Write-Warn2 "Неверный номер: $choice"
                continue
            }
        } else {
            Write-Warn2 "Неверный ввод: $choice"
            continue
        }

        if (-not (Test-IsAsciiPath $chosenBase)) {
            Write-Warn2 "Путь содержит не-ASCII символы ($chosenBase). Возможны сбои Python/Whisper/FFmpeg."
            $ackAscii = Read-Host "Продолжить с этим путём? [y/N]"
            if ($ackAscii -notmatch '^[YyДд]$') { continue }
        }
        if ($null -ne $chosenFreeGb -and $chosenFreeGb -lt 10) {
            Write-Warn2 "На диске свободно $chosenFreeGb ГБ (рекомендуется >= 10 ГБ для Python, ffmpeg, Whisper и кэша)."
            $ackSpace = Read-Host "Всё равно установить сюда? [y/N]"
            if ($ackSpace -notmatch '^[YyДд]$') { continue }
        }
        return $chosenBase
    }
}

if (-not $InstallDir) {
    if (-not $Update -and -not $Uninstall -and [Environment]::UserInteractive) {
        $BaseDir = Select-InstallBaseDir -PreferAscii:$UseAsciiBase
        $InstallDir = Join-Path $BaseDir "app"
        if (-not $DataDir) { $DataDir = Join-Path $BaseDir "data" }
    } elseif ($UseAsciiBase) {
        $BaseDir = if ($env:PUBLIC -and (Test-IsAsciiPath $env:PUBLIC)) { Join-Path $env:PUBLIC "boCut" } else { "C:\boCut" }
        try {
            New-Item -ItemType Directory -Force -Path $BaseDir | Out-Null
        } catch {
            $BaseDir = "C:\boCut"
        }
        $InstallDir = Join-Path $BaseDir "app"
        if (-not $DataDir) { $DataDir = Join-Path $BaseDir "data" }
        Write-Warn2 "Профиль Windows содержит не-ASCII символы ($env:LOCALAPPDATA) — ставлю в ASCII-путь: $BaseDir"
    } else {
        $InstallDir = Join-Path $env:LOCALAPPDATA "boCut\app"
    }
}
if (-not $DataDir) {
    $dataMarkerFile = Join-Path $InstallDir ".bocut_data_dir"
    $installMarkerFile = Join-Path $InstallDir ".bocut_install.json"
    $siblingData = Join-Path (Split-Path $InstallDir -Parent) "data"
    if (Test-Path $dataMarkerFile) {
        $DataDir = ([System.IO.File]::ReadAllText($dataMarkerFile)).Trim()
    }
    if (-not $DataDir -and (Test-Path $installMarkerFile)) {
        try {
            $info = Get-Content $installMarkerFile -Raw | ConvertFrom-Json
            if ($info.data_dir) { $DataDir = [string]$info.data_dir }
        } catch {}
    }
    if (-not $DataDir -and (Test-Path $siblingData)) {
        $DataDir = $siblingData
    }
    if (-not $DataDir) {
        if (-not (Test-IsAsciiPath $env:LOCALAPPDATA)) {
            $DataDir = $siblingData
        } else {
            $DataDir = Join-Path $env:LOCALAPPDATA "boCut\data"
        }
    }
}

$parentBase = Split-Path $InstallDir -Parent
$CacheDir = if (Test-IsAsciiPath $parentBase) { Join-Path $parentBase "cache" } else { "C:\Users\Public\boCut\cache" }
$AsciiCacheDir = $CacheDir
foreach ($sub in @("", "uv", "uv-python", "tmp", "hf", "torch")) {
    $d = if ($sub) { Join-Path $CacheDir $sub } else { $CacheDir }
    New-Item -ItemType Directory -Force -Path $d | Out-Null
}
$env:UV_CACHE_DIR = Join-Path $CacheDir "uv"
$env:UV_PYTHON_INSTALL_DIR = Join-Path $CacheDir "uv-python"
$env:TEMP = Join-Path $CacheDir "tmp"
$env:TMP = Join-Path $CacheDir "tmp"
$env:HF_HOME = Join-Path $CacheDir "hf"
$env:HF_HUB_CACHE = Join-Path $CacheDir "hf"
$env:TORCH_HOME = Join-Path $CacheDir "torch"

# Загрузка файла с повторами и отображением прогресса (MB/s, ETA).
function Invoke-DownloadRetry($Url, $OutFile, $Attempts = 5) {
    $lastErr = $null
    $curlCmd = Get-Command curl.exe -ErrorAction SilentlyContinue
    for ($i = 1; $i -le $Attempts; $i++) {
        try {
            if ($curlCmd) {
                & $curlCmd.Source --progress-bar -L -f --connect-timeout 20 --max-time 300 -o $OutFile $Url
                if ($LASTEXITCODE -eq 0 -and (Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 0)) {
                    return $true
                }
                throw "curl exit code $LASTEXITCODE"
            } else {
                Add-Type -AssemblyName System.Net.Http -ErrorAction SilentlyContinue
                $client = New-Object System.Net.Http.HttpClient
                $client.Timeout = [TimeSpan]::FromSeconds(300)
                try {
                    $resp = $client.GetAsync($Url, [System.Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
                    $resp.EnsureSuccessStatusCode() | Out-Null
                    $total = $resp.Content.Headers.ContentLength
                    $stream = $resp.Content.ReadAsStreamAsync().GetAwaiter().GetResult()
                    $fs = [System.IO.File]::Create($OutFile)
                    try {
                        $buf = New-Object byte[] 65536
                        $readTotal = [int64]0
                        $sw = [System.Diagnostics.Stopwatch]::StartNew()
                        $lastPrint = 0.0
                        while (($n = $stream.Read($buf, 0, $buf.Length)) -gt 0) {
                            $fs.Write($buf, 0, $n)
                            $readTotal += $n
                            $elapsed = $sw.Elapsed.TotalSeconds
                            if ($elapsed - $lastPrint -ge 0.25) {
                                $lastPrint = $elapsed
                                $mb = [math]::Round($readTotal / 1MB, 1)
                                $speed = if ($elapsed -gt 0.05) { [math]::Round(($readTotal / 1MB) / $elapsed, 2) } else { 0 }
                                if ($total -and $total -gt 0) {
                                    $totMb = [math]::Round($total / 1MB, 1)
                                    $pct = [math]::Min(100, [int][math]::Round(($readTotal * 100.0) / $total))
                                    $eta = if ($speed -gt 0.01) { [int][math]::Ceiling((($total - $readTotal) / 1MB) / $speed) } else { 0 }
                                    Write-Host ("`r  Загрузка: {0}% ({1}/{2} МБ) · {3} МБ/с · ETA {4}с   " -f $pct, $mb, $totMb, $speed, $eta) -NoNewline
                                } else {
                                    Write-Host ("`r  Загрузка: {0} МБ · {1} МБ/с   " -f $mb, $speed) -NoNewline
                                }
                            }
                        }
                        Write-Host ""
                    } finally {
                        $fs.Dispose()
                        $stream.Dispose()
                    }
                } finally {
                    $client.Dispose()
                }
                if ((Test-Path $OutFile) -and ((Get-Item $OutFile).Length -gt 0)) { return $true }
            }
        } catch {
            $lastErr = $_.Exception.Message
            Write-Warn2 "Загрузка не удалась (попытка $i/$Attempts): $lastErr"
            Start-Sleep -Seconds (2 * $i)
        }
    }
    if ($lastErr) { Write-Warn2 "Последняя ошибка загрузки: $lastErr" }
    return $false
}

$RepoUrl = "https://github.com/JAGUARWR/boCut_"

# Автоподхват системного прокси Windows для uv/загрузок (uv не читает системный прокси сам).
function Protect-UrlCredentials([string]$Url) {
    if (-not $Url) { return $Url }
    return ($Url -replace '(://)([^:/@\s]+):([^/@\s]+)@', '$1***:***@')
}

function Resolve-SystemProxyUrl([string]$RawServer) {
    $ps = ($RawServer | Out-String).Trim()
    if (-not $ps) { return $null }
    if ($ps -match "=") {
        $parts = @{}
        foreach ($kv in ($ps -split ";")) {
            if ($kv -match "=") {
                $k, $v = $kv -split "=", 2
                $parts[$k.Trim().ToLowerInvariant()] = $v.Trim()
            }
        }
        if ($parts["https"]) {
            $ps = $parts["https"]
        } elseif ($parts["http"]) {
            $ps = $parts["http"]
        } elseif ($parts["socks"]) {
            $sv = $parts["socks"]
            $ps = if ($sv -match "://") { $sv } else { "socks5h://$sv" }
        } else {
            return $null
        }
    }
    if ($ps -and $ps -notmatch "://") { $ps = "http://$ps" }
    try {
        $u = [Uri]$ps
        if (-not $u.Host -or $u.Port -le 0) { return $null }
        return $u.AbsoluteUri.TrimEnd("/")
    } catch {
        return $null
    }
}

function Test-ProxyReachable([string]$ProxyUrl) {
    try {
        $u = [Uri]$ProxyUrl
        $tcp = New-Object System.Net.Sockets.TcpClient
        $ar = $tcp.BeginConnect($u.Host, $u.Port, $null, $null)
        $ok = $ar.AsyncWaitHandle.WaitOne(1200, $false)
        if ($ok) { $tcp.EndConnect($ar) }
        $tcp.Close()
        return [bool]$ok
    } catch {
        return $false
    }
}

if (-not $env:HTTPS_PROXY -and -not $env:HTTP_PROXY) {
    try {
        $reg = Get-ItemProperty -Path "HKCU:\Software\Microsoft\Windows\CurrentVersion\Internet Settings" -ErrorAction Stop
        if ($reg.ProxyEnable -eq 1 -and $reg.ProxyServer) {
            $proxyUrl = Resolve-SystemProxyUrl ([string]$reg.ProxyServer)
            if ($proxyUrl -and (Test-ProxyReachable $proxyUrl)) {
                $env:HTTP_PROXY = $proxyUrl; $env:HTTPS_PROXY = $proxyUrl
                Write-Ok "Системный прокси подхвачен: $(Protect-UrlCredentials $proxyUrl)"
            } elseif ($proxyUrl) {
                Write-Warn2 "Системный прокси $(Protect-UrlCredentials $proxyUrl) недоступен — работаю напрямую"
            }
        }
    } catch { }
}

# ---------------------------------------------------------------- Uninstall
if ($Uninstall) {
    Write-Step "Удаление boCut Studio"
    $shell = New-Object -ComObject WScript.Shell
    foreach ($lnk in @(
        (Join-Path ([Environment]::GetFolderPath("Desktop")) "boCut Studio.lnk"),
        (Join-Path ([Environment]::GetFolderPath("Programs")) "boCut Studio.lnk")
    )) {
        if (Test-Path $lnk) { Remove-Item $lnk -Force; Write-Ok "Ярлык удалён: $lnk" }
    }
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    if ($userPath -and ($userPath -split ";" | Where-Object { $_ -eq $InstallDir })) {
        $newPath = (($userPath -split ";") | Where-Object { $_ -and $_ -ne $InstallDir }) -join ";"
        [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
        Write-Ok "InstallDir убран из PATH"
    }
    $removeData = Read-Host "Удалить также проекты и настройки ($DataDir)? [y/N]"
    if ($removeData -eq "y" -or $removeData -eq "Y") {
        if (Test-Path $DataDir) { Remove-Item $DataDir -Recurse -Force; Write-Ok "Данные удалены" }
    } else {
        Write-Warn2 "Данные сохранены: $DataDir"
    }
    if (Test-Path $InstallDir) {
        Remove-Item $InstallDir -Recurse -Force
        Write-Ok "Программа удалена: $InstallDir"
    }
    Write-Host "boCut Studio удалён." -ForegroundColor Green
    exit 0
}

Write-Host ""
Write-Host "  boCut Studio — установка через терминал (uv)" -ForegroundColor Magenta
Write-Host "  Код: $InstallDir" -ForegroundColor DarkGray
Write-Host "  Данные: $DataDir" -ForegroundColor DarkGray
Write-Host ""

# Мягкое предупреждение при запуске от администратора (выполнение не блокируем).
try {
    $isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    if ($isAdmin) {
        Write-Warn2 "Скрипт запущен от имени администратора. Рекомендуется запускать из обычного PowerShell."
    }
} catch { }

# ---------------------------------------------------------------- Этап 1: uv
Write-Step "Этап 1/5: проверка uv"
$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
$uvLocal = Join-Path $env:USERPROFILE ".local\bin\uv.exe"
if (-not $uvCmd -and (Test-Path $uvLocal)) {
    $env:PATH = (Join-Path $env:USERPROFILE ".local\bin") + ";" + $env:PATH
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
}
if (-not $uvCmd) {
    Write-Warn2 "uv не найден — устанавливаю официальный uv"
    try {
        Invoke-RestMethod -Uri "https://astral.sh/uv/install.ps1" | Invoke-Expression
    } catch {
        Fail "Не удалось установить uv: $($_.Exception.Message)"
    }
    $env:PATH = (Join-Path $env:USERPROFILE ".local\bin") + ";" + $env:PATH
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uvCmd) { Fail "uv не появился в PATH после установки" }
}
Write-Ok ("uv: " + (& uv --version))

# ---------------------------------------------------------------- Этап 2: исходники
Write-Step "Этап 2/5: исходники boCut"
$localSource = $null
if ($PSScriptRoot -and (Test-Path (Join-Path $PSScriptRoot "pyproject.toml")) -and (Test-Path (Join-Path $PSScriptRoot "studio\desktop.py"))) {
    $localSource = $PSScriptRoot
}

if (-not $Update -and $localSource -and ((Resolve-Path $localSource).Path -eq (Resolve-Path $InstallDir -ErrorAction SilentlyContinue).Path)) {
    Write-Ok "Запуск из уже установленной папки — копирую не требуется"
} elseif (-not $Update -and $localSource) {
    Write-Ok "Локальный источник: $localSource"
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    $oldDist = Join-Path $InstallDir "studio\web\dist"
    if (Test-Path $oldDist) { Remove-Item $oldDist -Recurse -Force -ErrorAction SilentlyContinue }
    $rc = (Start-Process robocopy -ArgumentList @(
        "`"$localSource`"", "`"$InstallDir`"", "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP",
        "/XD", ".git", ".venv", "node_modules", "__pycache__", "data", "logs", "temp", "output",
        "projects", "models_cache", "tools", "bin", ".qwen", "desktop.build", "desktop.dist", "staged_app",
        "build_deps", "build_models", "dist", "horizontal_cache", "music",
        "/XF", "*.mp4", "*.mkv", "*.wav", "*.db", "*.db-wal", "*.db-shm", "*.log", "*.map",
        ".env", ".env.local", "config.local.json", "bot_last_settings.json", "presets_webcams.json",
        "youtube_cookies.txt", "cookies.txt", "ai_client_id.txt", "runtime_rules.cache.json",
        "hardware_probe.json", "nuitka-crash-report.xml", ".bocut_install.json"
    ) -Wait -NoNewWindow -PassThru).ExitCode
    if ($rc -ge 8) { Fail "robocopy завершился с ошибкой (код $rc)" }
    Write-Ok "Исходники скопированы в $InstallDir"
} else {
    Write-Warn2 "Удалённая установка: скачиваю архив $RepoUrl ($Branch)"
    $tmpZip = Join-Path $env:TEMP "bocut-$Branch.zip"
    $tmpExtract = Join-Path $env:TEMP "bocut-extract-$([guid]::NewGuid().ToString('N'))"
    if (-not (Invoke-DownloadRetry "$RepoUrl/archive/refs/heads/$Branch.zip" $tmpZip 5)) {
        Fail "Не удалось скачать архив после 5 попыток (проверьте сеть/прокси): $RepoUrl"
    }
    Expand-Archive -Path $tmpZip -DestinationPath $tmpExtract -Force
    $inner = Get-ChildItem -Path $tmpExtract -Directory | Select-Object -First 1
    if (-not $inner) { Fail "Архив пуст" }
    New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
    $oldDist = Join-Path $InstallDir "studio\web\dist"
    if (Test-Path $oldDist) { Remove-Item $oldDist -Recurse -Force -ErrorAction SilentlyContinue }
    $rc = (Start-Process robocopy -ArgumentList @(
        "`"$($inner.FullName)`"", "`"$InstallDir`"", "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP",
        "/XD", ".venv", "data", "bin",
        "/XF", ".bocut_install.json"
    ) -Wait -NoNewWindow -PassThru).ExitCode
    if ($rc -ge 8) { Fail "robocopy архива завершился с ошибкой (код $rc)" }
    Remove-Item $tmpZip -Force -ErrorAction SilentlyContinue
    Remove-Item $tmpExtract -Recurse -Force -ErrorAction SilentlyContinue
    Write-Ok "Исходники распакованы в $InstallDir"
}

if (-not (Test-Path (Join-Path $InstallDir "studio\desktop.py"))) {
    Fail "В $InstallDir нет studio\desktop.py — установка невозможна"
}

# ---------------------------------------------------------------- Хелперы Python 3.12
function Invoke-NativeStep([scriptblock]$Action) {
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $global:LASTEXITCODE = 0
        & $Action *> $null
        return [int]$LASTEXITCODE
    } catch {
        return 1
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Test-PythonExecutable($ExePath) {
    if (-not $ExePath -or -not (Test-Path $ExePath)) { return $false }
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $global:LASTEXITCODE = 0
        & $ExePath -c "import sys; assert sys.version_info[:2] == (3, 12)" *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $prev
    }
}

function Find-SystemPython312 {
    # 1. Утилита py (официальный лаунчер python.org).
    $py = Get-Command py -ErrorAction SilentlyContinue
    if ($py) {
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $exe = (& py -3.12 -c "import sys; print(sys.executable)" 2>$null | Out-String).Trim()
            if ($exe -and (Test-PythonExecutable $exe)) { return $exe }
        } catch { } finally {
            $ErrorActionPreference = $prev
        }
    }
    # 2. Стандартные пути установки python.org.
    $cands = @(
        (Join-Path $env:LOCALAPPDATA "Programs\Python\Python312\python.exe"),
        "C:\Program Files\Python312\python.exe",
        (Join-Path $env:ProgramFiles "Python312\python.exe")
    )
    foreach ($c in $cands) {
        if (Test-PythonExecutable $c) { return $c }
    }
    # 3. python/python3 из PATH (не заглушка Microsoft Store и строго 3.12).
    foreach ($name in @("python", "python3")) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($cmd -and $cmd.Source -and ($cmd.Source -notmatch "WindowsApps")) {
            if (Test-PythonExecutable $cmd.Source) { return $cmd.Source }
        }
    }
    return $null
}

function Remove-BrokenVenv($VenvDir) {
    if (Test-Path $VenvDir) {
        Remove-Item $VenvDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}

function New-BoCutVenv($VenvDir, $VenvPy) {
    # Попытка 1: системный подписанный Python 3.12 (если уже установлен).
    $sysPy = Find-SystemPython312
    if ($sysPy) {
        Write-Ok "Найден системный Python 3.12: $sysPy"
        $rc = Invoke-NativeStep { & uv venv --python "$sysPy" --no-managed-python "$VenvDir" }
        if ($rc -ne 0 -or -not (Test-PythonExecutable $VenvPy)) {
            Remove-BrokenVenv $VenvDir
            Invoke-NativeStep { & $sysPy -m venv "$VenvDir" } | Out-Null
        }
        if (Test-PythonExecutable $VenvPy) { return $true }
    } else {
        # Попытка 2: штатный uv с предпочтением системного Python.
        Invoke-NativeStep { & uv venv --python 3.12 --python-preference system "$VenvDir" } | Out-Null
        if (Test-PythonExecutable $VenvPy) { return $true }
    }

    # Попытка 3: починка битого кэша uv (0xc0e90002 / сбой запуска).
    Write-Warn2 "Сбой запуска встроенного Python из uv — пробую переустановить кэш Python 3.12..."
    Invoke-NativeStep { & uv python uninstall 3.12 } | Out-Null
    Invoke-NativeStep { & uv python install --reinstall 3.12 } | Out-Null
    Remove-BrokenVenv $VenvDir
    Invoke-NativeStep { & uv venv --python 3.12 "$VenvDir" } | Out-Null
    if (Test-PythonExecutable $VenvPy) { return $true }

    # Попытка 4: официальный подписанный Python 3.12 через winget.
    $winget = Get-Command winget -ErrorAction SilentlyContinue
    if ($winget) {
        Write-Warn2 "Windows или антивирус блокирует портативный Python из uv (0xc0e90002). Ставлю официальный подписанный Python 3.12..."
        $prev = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            & winget install -e --id Python.Python.3.12 --scope user --accept-source-agreements --accept-package-agreements
        } catch { } finally {
            $ErrorActionPreference = $prev
        }
        $sysPy = Find-SystemPython312
        if ($sysPy) {
            Remove-BrokenVenv $VenvDir
            Invoke-NativeStep { & uv venv --python "$sysPy" --no-managed-python "$VenvDir" } | Out-Null
            if (-not (Test-PythonExecutable $VenvPy)) {
                Remove-BrokenVenv $VenvDir
                Invoke-NativeStep { & $sysPy -m venv "$VenvDir" } | Out-Null
            }
            if (Test-PythonExecutable $VenvPy) { return $true }
        }
    }
    return $false
}

# ---------------------------------------------------------------- Этап 3: Python + зависимости
Write-Step "Этап 3/5: Python 3.12 и зависимости (uv)"
$venvDir = Join-Path $InstallDir ".venv"
$venvPy = Join-Path $venvDir "Scripts\python.exe"
if (Test-PythonExecutable $venvPy) {
    Write-Ok "venv уже существует и исправен — переиспользую (без пересоздания)"
} else {
    Remove-BrokenVenv $venvDir
    if (-not (New-BoCutVenv $venvDir $venvPy)) {
        Write-Err2 "Не удалось создать рабочее окружение Python 3.12."
        Write-Host ""
        Write-Host "  Что сделать:" -ForegroundColor Yellow
        Write-Host "  1. Установите официальный Python 3.12 (Windows installer 64-bit) с https://www.python.org/downloads/" -ForegroundColor Yellow
        Write-Host "     обязательно с галочкой 'Add python.exe to PATH'." -ForegroundColor Yellow
        Write-Host "  2. Закройте PowerShell, откройте обычный PowerShell (без прав администратора)" -ForegroundColor Yellow
        Write-Host "     и снова запустите команду установки boCut." -ForegroundColor Yellow
        Write-Host ""
        Fail "Установка прервана: нет рабочего Python 3.12"
    }
}
Write-Ok "venv: $venvDir"

$reqFile = Join-Path $InstallDir "requirements.txt"
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    & uv pip install --python "$venvPy" -r "$reqFile"
    $uvPipRc = [int]$LASTEXITCODE
} catch {
    $uvPipRc = 1
} finally {
    $ErrorActionPreference = $prevEap
}
if ($uvPipRc -ne 0 -and ($env:HTTP_PROXY -or $env:HTTPS_PROXY -or $env:ALL_PROXY)) {
    Write-Warn2 "uv pip install через прокси не удался — пробую напрямую без прокси..."
    $savedHttp = $env:HTTP_PROXY; $savedHttps = $env:HTTPS_PROXY; $savedAll = $env:ALL_PROXY; $savedNo = $env:NO_PROXY
    $env:HTTP_PROXY = ""; $env:HTTPS_PROXY = ""; $env:ALL_PROXY = ""; $env:NO_PROXY = "*"
    $ErrorActionPreference = "Continue"
    try {
        & uv pip install --python "$venvPy" -r "$reqFile"
        $uvPipRc = [int]$LASTEXITCODE
    } catch {
        $uvPipRc = 1
    } finally {
        $ErrorActionPreference = $prevEap
        $env:HTTP_PROXY = $savedHttp; $env:HTTPS_PROXY = $savedHttps; $env:ALL_PROXY = $savedAll; $env:NO_PROXY = $savedNo
    }
}
if ($uvPipRc -ne 0) {
    Write-Warn2 "uv pip install не удался — пробую pip внутри проверенного venv"
    Invoke-NativeStep { & "$venvPy" -m ensurepip --upgrade } | Out-Null
    $prevEap2 = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & "$venvPy" -m pip install --disable-pip-version-check -r "$reqFile"
        $pipRc = [int]$LASTEXITCODE
    } catch {
        $pipRc = 1
    } finally {
        $ErrorActionPreference = $prevEap2
    }
    if ($pipRc -ne 0) { Fail "Не удалось установить зависимости (uv и pip)" }
}
Write-Ok "Зависимости установлены"

# ---------------------------------------------------------------- Этап 4: бинарники
Write-Step "Этап 4/5: бинарники ffmpeg/ffprobe/yt-dlp/deno"
$binDir = Join-Path $InstallDir "bin"
$modelsDir = Join-Path $InstallDir "assets\models"
& $venvPy (Join-Path $InstallDir "build\prepare_vendor.py") --bin-dir $binDir --models-dir $modelsDir
if ($LASTEXITCODE -ne 0) { Fail "prepare_vendor не подготовил бинарники" }
Write-Ok "Бинарники готовы: $binDir"

# ---------------------------------------------------------------- Этап 5: запуск, PATH, ярлыки
Write-Step "Этап 5/5: команда bocut, PATH и ярлыки"
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

# Маркер установки: код отдельно от данных (обновления не затирают DataDir).
$utf8NoBom = New-Object System.Text.UTF8Encoding $false
$marker = @{
    install_dir = $InstallDir
    data_dir    = $DataDir
    branch      = $Branch
    version     = "1.9.0"
} | ConvertTo-Json
[System.IO.File]::WriteAllText((Join-Path $InstallDir ".bocut_install.json"), $marker, $utf8NoBom)
[System.IO.File]::WriteAllText((Join-Path $InstallDir ".bocut_data_dir"), $DataDir, $utf8NoBom)

# Сохраняем пути кэша в DataDir\.env, чтобы модели и временные файлы не уходили на C:\
$envFilePath = Join-Path $DataDir ".env"
$envLines = if (Test-Path $envFilePath) { [System.IO.File]::ReadAllLines($envFilePath) } else { @() }
$cacheVars = [ordered]@{
    "HF_HOME"      = (Join-Path $CacheDir "hf")
    "HF_HUB_CACHE" = (Join-Path $CacheDir "hf")
    "TORCH_HOME"   = (Join-Path $CacheDir "torch")
    "TEMP"         = (Join-Path $CacheDir "tmp")
    "TMP"          = (Join-Path $CacheDir "tmp")
}
$newEnvLines = [System.Collections.Generic.List[string]]::new()
foreach ($ln in $envLines) { $newEnvLines.Add($ln) }
$addedCacheVar = $false
foreach ($k in $cacheVars.Keys) {
    $hasKey = $false
    foreach ($ln in $envLines) {
        if ($ln -match "^\s*$k\s*=") { $hasKey = $true; break }
    }
    if (-not $hasKey) {
        $newEnvLines.Add("$k=$($cacheVars[$k])")
        $addedCacheVar = $true
    }
}
if ($addedCacheVar -or -not (Test-Path $envFilePath)) {
    [System.IO.File]::WriteAllLines($envFilePath, $newEnvLines.ToArray(), $utf8NoBom)
}

# bocut.cmd (строго UTF-8 БЕЗ BOM)
$cmdPath = Join-Path $InstallDir "bocut.cmd"
$hfLine = @"
set "HF_HOME=$($cacheVars['HF_HOME'])"
set "HF_HUB_CACHE=$($cacheVars['HF_HUB_CACHE'])"
set "TORCH_HOME=$($cacheVars['TORCH_HOME'])"
set "TEMP=$($cacheVars['TEMP'])"
set "TMP=$($cacheVars['TMP'])"

"@
$cmdContent = @"
@echo off
setlocal
chcp 65001 >nul
set "BOCUT_HOME=%~dp0"
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
$hfLine`if "%~1"=="" goto run
if /i "%~1"=="update" goto update
if /i "%~1"=="doctor" goto doctor
if /i "%~1"=="uninstall" goto uninstall
echo Unknown command: %~1  (use: bocut ^| update ^| doctor ^| uninstall)
exit /b 1
:run
start "" "%BOCUT_HOME%.venv\Scripts\pythonw.exe" -X utf8 "%BOCUT_HOME%studio\desktop.py"
exit /b 0
:update
powershell -NoProfile -ExecutionPolicy Bypass -Command "`$u='https://raw.githubusercontent.com/JAGUARWR/boCut_/$Branch/install.ps1'; `$t=Join-Path `$env:TEMP 'bocut_update_install.ps1'; try { [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri `$u -OutFile `$t -UseBasicParsing -TimeoutSec 20; if ((Test-Path `$t) -and (Get-Item `$t).Length -gt 1024) { & `$t -Update -InstallDir '%BOCUT_HOME%.' ; exit `$LASTEXITCODE } } catch {}; & '%BOCUT_HOME%install.ps1' -Update -InstallDir '%BOCUT_HOME%.' ; exit `$LASTEXITCODE"
exit /b %ERRORLEVEL%
:doctor
"%BOCUT_HOME%.venv\Scripts\python.exe" -X utf8 "%BOCUT_HOME%studio\desktop.py" --doctor
exit /b 0
:uninstall
powershell -NoProfile -ExecutionPolicy Bypass -File "%BOCUT_HOME%install.ps1" -Uninstall -InstallDir "%BOCUT_HOME%."
exit /b 0
"@
[System.IO.File]::WriteAllText($cmdPath, $cmdContent, $utf8NoBom)
Write-Ok "bocut.cmd создан"

# PATH (HKCU\Environment)
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $userPath) { $userPath = "" }
if (-not (($userPath -split ";") | Where-Object { $_ -eq $InstallDir })) {
    $newPath = if ($userPath.TrimEnd(";")) { $userPath.TrimEnd(";") + ";" + $InstallDir } else { $InstallDir }
    [Environment]::SetEnvironmentVariable("Path", $newPath, "User")
    Write-Ok "InstallDir добавлен в пользовательский PATH (новые окна терминала)"
} else {
    Write-Ok "InstallDir уже в PATH"
}

# Ярлыки (Рабочий стол + Пуск), запуск через pythonw.exe без консоли.
$shell = New-Object -ComObject WScript.Shell
$pythonw = Join-Path $venvDir "Scripts\pythonw.exe"
$icon = Join-Path $InstallDir "assets\icon.ico"
foreach ($folder in @([Environment]::GetFolderPath("Desktop"), [Environment]::GetFolderPath("Programs"))) {
    $lnk = Join-Path $folder "boCut Studio.lnk"
    $sc = $shell.CreateShortcut($lnk)
    $sc.TargetPath = $pythonw
    $sc.Arguments = "-X utf8 `"$(Join-Path $InstallDir 'studio\desktop.py')`""
    $sc.WorkingDirectory = $InstallDir
    if (Test-Path $icon) { $sc.IconLocation = $icon }
    $sc.Description = "boCut Studio — нарезка видео в Shorts/Reels"
    $sc.Save()
}
Write-Ok "Ярлыки созданы (Рабочий стол и меню Пуск)"

Write-Host ""
Write-Host "  Готово! boCut Studio установлен." -ForegroundColor Green
Write-Host ""
Write-Host "  Запуск:    bocut   (или ярлык 'boCut Studio' на рабочем столе)" -ForegroundColor White
Write-Host "  Обновление: bocut update" -ForegroundColor White
Write-Host "  Диагностика: bocut doctor" -ForegroundColor White
Write-Host "  Удаление:  bocut uninstall" -ForegroundColor White
Write-Host ""
Write-Host "  Откройте НОВОЕ окно терминала, чтобы команда bocut появилась в PATH." -ForegroundColor DarkGray
Write-Host "  Данные и проекты: $DataDir" -ForegroundColor DarkGray
Write-Host ""
