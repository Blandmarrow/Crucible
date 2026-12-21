# manage.ps1 - Crucible launcher (Windows)
# Usage: .\manage.ps1 <setup|start|update|dev> [-Lan]
#   -Lan (start, dev; --lan also accepted): listen on every network interface so
#   other devices can connect. Off by default - the API has no authentication.
#   CRUCIBLE_HOST in the environment or .env sets the bind address persistently;
#   see scripts\bind_host.py.

# Deliberately a simple (non-advanced) script - no [Parameter()]/[CmdletBinding()]
# attributes - so an argument the binder does not recognise, such as the POSIX-style
# --lan, lands in $args instead of failing the whole invocation.
param(
    [ValidateSet("setup", "start", "update", "dev")]
    [string]$Command,
    [switch]$Lan
)

$ErrorActionPreference = "Stop"
$ROOT = $PSScriptRoot

# $args is per-scope: read it here, at script scope, before any function shadows it.
$script:LanRequested = [bool]$Lan
foreach ($extra in $args) {
    if ("$extra" -eq "--lan") {
        $script:LanRequested = $true
    } else {
        Write-Host "Unknown option: $extra" -ForegroundColor Red
        Write-Host "Usage: .\manage.ps1 <setup|start|update|dev> [-Lan]" -ForegroundColor Red
        exit 1
    }
}
if ($script:LanRequested -and $Command -and $Command -ne "start" -and $Command -ne "dev") {
    Write-Host "-Lan applies to start and dev only." -ForegroundColor Red
    exit 1
}

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

# The locked Vite and @vitejs/plugin-react declare engines ^20.19.0 || >=22.12.0
# (frontend\package.json mirrors it). Major alone is not enough: Node 20.0-20.18
# and 22.0-22.11 install fine and then fail the build.
$script:NodeRequirement = "20.19+ or 22.12+"

function Test-IsPortable {
    return ((Test-Path "$ROOT\.portable") -and (Test-Path "$ROOT\python\python.exe"))
}

function Test-HasPrebuiltFrontend {
    return ((Test-IsPortable) -and (Test-Path "$ROOT\frontend\dist\index.html") -and (-not (Test-Path "$ROOT\frontend\src")))
}

function Get-PreferredPython {
    $venvPy = "$ROOT\venv\Scripts\python.exe"
    if ((Test-Path $venvPy) -and (Test-VenvHealthy)) { return $venvPy }
    $portablePy = "$ROOT\python\python.exe"
    if (Test-Path $portablePy) { return $portablePy }
    return "python"
}

$script:VenvStatusCache = $null

function Test-RunnablePythonExe {
    param([string]$ExePath)
    if (-not $ExePath) { return $false }
    if ($ExePath -match '(?i)\\WindowsApps\\python[^\\]*\.exe$') { return $false }
    if (-not (Test-Path -LiteralPath $ExePath)) { return $false }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $ok = $false
    try {
        $ver = & $ExePath --version 2>&1
        if ($LASTEXITCODE -eq 0 -and "$ver" -match "Python \d+\.\d+") { $ok = $true }
    } catch {
        $ok = $false
    } finally {
        $ErrorActionPreference = $prevEap
        $global:LASTEXITCODE = 0
    }
    return $ok
}

function Find-BasePythonForRepair {
    if ((Test-IsPortable) -and (Test-Path "$ROOT\python\python.exe")) {
        return "$ROOT\python\python.exe"
    }
    $cfgPath = "$ROOT\venv\pyvenv.cfg"
    $cfgMm = $null
    if (Test-Path -LiteralPath $cfgPath) {
        $cfgExe = $null
        $cfgHome = $null
        foreach ($line in (Get-Content -LiteralPath $cfgPath -ErrorAction SilentlyContinue)) {
            if ($line -match "^\s*executable\s*=\s*(.+)$") { $cfgExe = $Matches[1].Trim() }
            elseif ($line -match "^\s*home\s*=\s*(.+)$") { $cfgHome = $Matches[1].Trim() }
            elseif ($line -match "^\s*version\s*=\s*(\d+\.\d+)") { $cfgMm = $Matches[1].Trim() }
        }
        if ($cfgExe -and (Test-RunnablePythonExe $cfgExe)) { return $cfgExe }
        if ($cfgHome) {
            $homePy = Join-Path $cfgHome "python.exe"
            if (Test-RunnablePythonExe $homePy) { return $homePy }
        }
    }
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $pyTags = @()
        if ($cfgMm) { $pyTags += "-$cfgMm" }
        if ($cfgMm -ne "3.12") { $pyTags += "-3.12" }
        foreach ($tag in $pyTags) {
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                $pyPath = (& py $tag -c "import sys; print(sys.executable)" 2>$null | Select-Object -First 1)
                $pyCode = $LASTEXITCODE
            } catch {
                $pyPath = $null
                $pyCode = 1
            } finally {
                $ErrorActionPreference = $prevEap
                $global:LASTEXITCODE = 0
            }
            if ($pyCode -eq 0 -and $pyPath) {
                $trimmed = ("$pyPath").Trim()
                if (Test-RunnablePythonExe $trimmed) { return $trimmed }
            }
        }
    }
    foreach ($cmd in @("python", "python3")) {
        $found = Get-Command $cmd -ErrorAction SilentlyContinue
        if ($found -and $found.Source -and (Test-RunnablePythonExe $found.Source)) {
            return $found.Source
        }
    }
    return $null
}

function Get-VenvStatus {
    # Returns "healthy", "repairable" (moved/stale but site-packages intact and
    # base Python matches major.minor), or "broken". Caches "healthy" for the
    # current process to avoid spawning nested Python probes repeatedly per start.
    if ($script:VenvStatusCache -eq "healthy") { return "healthy" }
    if (-not (Test-Path "$ROOT\venv\Scripts\python.exe")) {
        if (-not (Test-Path "$ROOT\venv\pyvenv.cfg")) { return "broken" }
    }
    $repairScript = "$ROOT\scripts\repair_venv.py"
    if (Test-Path -LiteralPath $repairScript) {
        $basePy = Find-BasePythonForRepair
        if ($basePy) {
            $checkArgs = @($repairScript, "--check", "$ROOT\venv", "--quiet")
            if (Test-IsPortable) {
                $checkArgs += @("--portable-python", "$ROOT\python")
            }
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            $code = -1
            try {
                & $basePy @checkArgs 2>&1 | Out-Null
                $code = $LASTEXITCODE
            } catch {
                $code = -1
            } finally {
                $ErrorActionPreference = $prevEap
                $global:LASTEXITCODE = 0
            }
            if ($code -eq 0) {
                $script:VenvStatusCache = "healthy"
                return "healthy"
            }
            if ($code -eq 2) { return "repairable" }
            if ($code -eq 1) { return "broken" }
            # Unexpected exit code (e.g. Store stub 9009): fall through to direct probe.
        }
    }
    # Fallback probe when repair_venv.py or a base Python is absent (e.g. minimal tests).
    if (-not (Test-Path "$ROOT\venv\Scripts\python.exe")) { return "broken" }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $code = 1
    try {
        $venvVer = & "$ROOT\venv\Scripts\python.exe" --version 2>&1
        $code = $LASTEXITCODE
    } catch {
        $venvVer = $null
        $code = 1
    } finally {
        $ErrorActionPreference = $prevEap
        $global:LASTEXITCODE = 0
    }
    if ($code -eq 0 -and "$venvVer" -match "Python (\d+)\.(\d+)") {
        $vMaj = [int]$Matches[1]; $vMin = [int]$Matches[2]
        if (($vMaj -gt 3 -or ($vMaj -eq 3 -and $vMin -ge 12)) -and ("$venvVer" -notmatch "(a|b|rc)\d+")) {
            $script:VenvStatusCache = "healthy"
            return "healthy"
        }
    }
    return "broken"
}

function Test-VenvHealthy {
    return ((Get-VenvStatus) -eq "healthy")
}

function Repair-MovedVenv {
    # Repair a moved venv in place without re-downloading site-packages.
    $script:VenvStatusCache = $null
    $status = Get-VenvStatus
    if ($status -eq "healthy") { return $true }
    if ($status -ne "repairable") { return $false }

    $repairScript = "$ROOT\scripts\repair_venv.py"
    $basePy = Find-BasePythonForRepair
    if (-not $basePy -or -not (Test-Path -LiteralPath $repairScript)) { return $false }

    Write-Host "Detected moved or stale virtual environment - repairing in place (keeping installed packages)..." -ForegroundColor Yellow
    $repairArgs = @($repairScript, "--repair", "$ROOT\venv")
    if (Test-IsPortable) {
        $repairArgs += @("--portable-python", "$ROOT\python")
    }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    $code = 1
    try {
        & $basePy @repairArgs
        $code = $LASTEXITCODE
    } catch {
        $code = 1
    } finally {
        $ErrorActionPreference = $prevEap
        $global:LASTEXITCODE = 0
    }
    if ($code -eq 0) {
        $script:VenvStatusCache = "healthy"
        Write-Host "  Virtual environment repaired in place." -ForegroundColor Green
        return $true
    }
    Write-Host "  In-place repair did not succeed - full setup will recreate the venv." -ForegroundColor Yellow
    return $false
}

function Read-Consent {
    # Centralised user consent for install/update steps.
    # In GUI mode (CRUCIBLE_GUI_MODE=1), scripts\launcher.ps1 has already
    # collected explicit checkbox selections and passes them via CRUCIBLE_OPT_*.
    # In CLI mode, prompts interactively with Read-Host unless stdin is redirected.
    param(
        [string]$Prompt,
        [string]$GuiEnvVar,
        [bool]$DefaultYes = $true
    )
    if ($env:CRUCIBLE_GUI_MODE -eq "1") {
        $val = [System.Environment]::GetEnvironmentVariable($GuiEnvVar)
        if ($val -eq "1") { return $true }
        if ($val -eq "0") { return $false }
        return $DefaultYes
    }
    if ([System.Console]::IsInputRedirected) { return $DefaultYes }
    $reply = Read-Host $Prompt
    if ($reply -eq "") { return $DefaultYes }
    return ($reply -match "^[Yy]")
}

function Get-LocalVersion {
    $verFile = "$ROOT\backend\version.py"
    if (-not (Test-Path $verFile)) { return "0.0.0" }
    $content = Get-Content -LiteralPath $verFile -Raw
    if ($content -match '__version__\s*=\s*"([^"]+)"') {
        return $Matches[1].Trim()
    }
    return "0.0.0"
}

function Compare-SemVer {
    param([string]$Left, [string]$Right)
    $lParts = ($Left.TrimStart("v", "V") -split "\.") | ForEach-Object { if ($_ -match "^\d+") { [int]$Matches[0] } else { 0 } }
    $rParts = ($Right.TrimStart("v", "V") -split "\.") | ForEach-Object { if ($_ -match "^\d+") { [int]$Matches[0] } else { 0 } }
    for ($i = 0; $i -lt 3; $i++) {
        $lv = if ($i -lt $lParts.Count) { $lParts[$i] } else { 0 }
        $rv = if ($i -lt $rParts.Count) { $rParts[$i] } else { 0 }
        if ($lv -lt $rv) { return -1 }
        if ($lv -gt $rv) { return 1 }
    }
    return 0
}

function Get-SamPipSpec {
    # Portable installs (and any machine without git) install SAM2/SAM3 from
    # GitHub's direct zip archive URL so git.exe is never required.
    param([string]$Repo)
    if ((Test-IsPortable) -or (-not (Get-Command git -ErrorAction SilentlyContinue))) {
        return "https://github.com/$Repo/archive/refs/heads/main.zip"
    }
    return "git+https://github.com/$Repo.git"
}

function Install-Sam2Package {
    $spec = Get-SamPipSpec -Repo "facebookresearch/sam2"
    $hadBuildVar = Test-Path Env:SAM2_BUILD_CUDA
    $prevBuildVar = $env:SAM2_BUILD_CUDA
    # Skip compiling SAM2's optional CUDA C++ extension when no compiler/nvcc is
    # installed (the typical non-developer Windows machine).
    if (-not $hadBuildVar -and (-not (Get-Command nvcc -ErrorAction SilentlyContinue) -or -not (Get-Command cl -ErrorAction SilentlyContinue))) {
        $env:SAM2_BUILD_CUDA = "0"
    }
    try {
        & "$ROOT\venv\Scripts\python.exe" -m pip install $spec pycocotools --quiet
        return ($LASTEXITCODE -eq 0)
    } finally {
        if ($hadBuildVar) {
            $env:SAM2_BUILD_CUDA = $prevBuildVar
        } else {
            Remove-Item Env:SAM2_BUILD_CUDA -ErrorAction SilentlyContinue
        }
    }
}

function Install-Sam3Package {
    # --no-deps: sam3 pins numpy<2 and ftfy==6.1.1, which conflict with
    # requirements.txt; its real runtime deps are installed explicitly.
    $spec = Get-SamPipSpec -Repo "facebookresearch/sam3"
    & "$ROOT\venv\Scripts\python.exe" -m pip install $spec --no-deps --quiet
    if ($LASTEXITCODE -eq 0) {
        & "$ROOT\venv\Scripts\python.exe" -m pip install iopath ftfy pycocotools "setuptools<81" --quiet
    }
    return ($LASTEXITCODE -eq 0)
}

function Expand-ZipSafely {
    # Zip-Slip-safe extractor using .NET ZipFile (PS5.1's Expand-Archive 1.0.1.0
    # does not reliably reject '..' or rooted entry paths during extraction).
    param(
        [string]$ZipPath,
        [string]$DestinationPath
    )
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    if (-not (Test-Path $DestinationPath)) {
        New-Item -ItemType Directory -Path $DestinationPath -Force | Out-Null
    }
    $destFull = [System.IO.Path]::GetFullPath($DestinationPath).TrimEnd("\", "/")
    $destPrefix = $destFull + [System.IO.Path]::DirectorySeparatorChar

    $zip = [System.IO.Compression.ZipFile]::OpenRead($ZipPath)
    try {
        foreach ($entry in $zip.Entries) {
            $rawName = $entry.FullName
            if (-not $rawName) { continue }
            $normName = $rawName.Replace("/", "\")
            if ([System.IO.Path]::IsPathRooted($normName) -or $normName.StartsWith("\") -or $normName -match "^[A-Za-z]:") {
                throw "Unsafe rooted entry in archive: $rawName"
            }
            $segments = $normName -split "\\"
            if ($segments -contains "..") {
                throw "Unsafe path traversal entry in archive: $rawName"
            }
            $targetPath = [System.IO.Path]::GetFullPath([System.IO.Path]::Combine($destFull, $normName))
            if (-not $targetPath.StartsWith($destPrefix, [System.StringComparison]::OrdinalIgnoreCase)) {
                throw "Archive entry escapes destination: $rawName"
            }
            if ($rawName.EndsWith("/") -or $rawName.EndsWith("\")) {
                if (-not (Test-Path $targetPath)) {
                    New-Item -ItemType Directory -Path $targetPath -Force | Out-Null
                }
            } else {
                $parentDir = [System.IO.Path]::GetDirectoryName($targetPath)
                if ($parentDir -and -not (Test-Path $parentDir)) {
                    New-Item -ItemType Directory -Path $parentDir -Force | Out-Null
                }
                [System.IO.Compression.ZipFileExtensions]::ExtractToFile($entry, $targetPath, $true)
            }
        }
    } finally {
        $zip.Dispose()
    }
}

$script:PortablePayloadDirs = @("backend", "frontend\dist", "docs", "extras")
$script:PortablePayloadFiles = @(
    "frontend\public\favicon.svg",
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    ".env.example",
    ".portable"
)
# Launcher/self files are backed up by COPY (not Move) and overwritten LAST so a
# hard crash mid-swap never leaves Crucible.bat, manage.ps1 or launcher.ps1 missing.
$script:PortableSelfDirs = @("scripts")
$script:PortableSelfFiles = @("manage.ps1", "Crucible.bat")
$script:PortableReplaceDirs = $script:PortablePayloadDirs + $script:PortableSelfDirs
$script:PortableReplaceFiles = $script:PortablePayloadFiles + $script:PortableSelfFiles

function Test-CrucibleServerRunning {
    # Probe /api/v1/health on the configured host/port before modifying app files
    # or packages. Python does not hold file locks on backend/*.py on Windows, so
    # an OS rename check alone will not stop an update against a live server.
    $probeHost = "127.0.0.1"
    $probePort = 8000
    $resolved = $false
    if (Test-Path "$ROOT\scripts\bind_host.py") {
        $out = @(Invoke-BindHostScript -ExtraArgs @("--describe") | ForEach-Object { ([string]$_).Trim() })
        if ($out.Count -ge 4 -and $out[1] -and $out[3]) {
            $browse = $out[1]
            $probeHost = if ($browse -eq "localhost") { "127.0.0.1" } else { $browse }
            $pNum = 0
            if ([int]::TryParse($out[3], [ref]$pNum) -and $pNum -ge 1 -and $pNum -le 65535) {
                $probePort = $pNum
                $resolved = $true
            }
        }
    }
    if (-not $resolved) {
        if ($env:CRUCIBLE_HOST) {
            $hTrim = $env:CRUCIBLE_HOST.Trim()
            if ($hTrim -and $hTrim -ne "0.0.0.0" -and $hTrim -ne "::" -and $hTrim -ne "localhost") {
                $probeHost = $hTrim
            }
        }
        if ($env:CRUCIBLE_PORT) {
            $pNum = 0
            if ([int]::TryParse($env:CRUCIBLE_PORT.Trim(), [ref]$pNum) -and $pNum -ge 1 -and $pNum -le 65535) {
                $probePort = $pNum
            }
        }
    }
    $urlHost = if ($probeHost -match ":" -and -not $probeHost.StartsWith("[")) { "[$probeHost]" } else { $probeHost }
    $baseUrl = "http://${urlHost}:$probePort"
    try {
        $req = [System.Net.HttpWebRequest]::Create("$baseUrl/api/v1/health")
        $req.Method = "GET"
        $req.Proxy = $null
        $req.KeepAlive = $false
        $req.Timeout = 1500
        $req.ReadWriteTimeout = 1500
        $resp = $req.GetResponse()
        try {
            if ([int]$resp.StatusCode -eq 200) {
                $reader = New-Object System.IO.StreamReader($resp.GetResponseStream(), [System.Text.Encoding]::UTF8)
                try {
                    $body = $reader.ReadToEnd()
                    if ($body -like '*"status"*' -and $body -like '*"ok"*') {
                        return $baseUrl
                    }
                } finally {
                    $reader.Dispose()
                }
            }
        } finally {
            $resp.Close()
        }
    } catch { }
    return $null
}

function Sync-DirectoryInPlace {
    # Overlay $SourceDir onto $DestDir without removing $DestDir first, then
    # prune files in $DestDir that are absent from $SourceDir. Keeps live scripts
    # (like scripts\launcher.ps1) continuously present during a swap or rollback.
    param(
        [string]$SourceDir,
        [string]$DestDir
    )
    if (-not (Test-Path -LiteralPath $SourceDir)) { return }
    if (-not (Test-Path -LiteralPath $DestDir)) {
        New-Item -ItemType Directory -Path $DestDir -Force | Out-Null
    }
    $srcFull = [System.IO.Path]::GetFullPath($SourceDir).TrimEnd("\", "/")
    $dstFull = [System.IO.Path]::GetFullPath($DestDir).TrimEnd("\", "/")
    $expectedRel = New-Object "System.Collections.Generic.HashSet[string]" ([System.StringComparer]::OrdinalIgnoreCase)
    $expectedDirs = New-Object "System.Collections.Generic.HashSet[string]" ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($dir in (Get-ChildItem -LiteralPath $srcFull -Recurse -Directory -ErrorAction SilentlyContinue)) {
        $relDir = $dir.FullName.Substring($srcFull.Length + 1)
        [void]$expectedDirs.Add($relDir)
    }

    foreach ($item in (Get-ChildItem -LiteralPath $srcFull -Recurse -File)) {
        $rel = $item.FullName.Substring($srcFull.Length + 1)
        [void]$expectedRel.Add($rel)
        $target = Join-Path $dstFull $rel
        $parent = Split-Path -Parent $target
        if ($parent -and -not (Test-Path -LiteralPath $parent)) {
            New-Item -ItemType Directory -Path $parent -Force | Out-Null
        }
        Copy-Item -LiteralPath $item.FullName -Destination $target -Force
    }
    if ($expectedRel.Count -gt 0) {
        foreach ($existing in (Get-ChildItem -LiteralPath $dstFull -Recurse -File -ErrorAction SilentlyContinue)) {
            $rel = $existing.FullName.Substring($dstFull.Length + 1)
            if ($rel -match '(^|\\)__pycache__(\\|$)') { continue }
            if (-not $expectedRel.Contains($rel)) {
                Remove-Item -LiteralPath $existing.FullName -Force -ErrorAction SilentlyContinue
            }
        }
        $dstDirs = @(Get-ChildItem -LiteralPath $dstFull -Recurse -Directory -ErrorAction SilentlyContinue | Sort-Object { $_.FullName.Length } -Descending)
        foreach ($d in $dstDirs) {
            $relDir = $d.FullName.Substring($dstFull.Length + 1)
            if ($relDir -match '(^|\\)__pycache__(\\|$)') { continue }
            if (-not $expectedDirs.Contains($relDir)) {
                $remaining = @(Get-ChildItem -LiteralPath $d.FullName -Force -ErrorAction SilentlyContinue)
                if ($remaining.Count -eq 0) {
                    Remove-Item -LiteralPath $d.FullName -Force -ErrorAction SilentlyContinue
                }
            }
        }
    }
}

function Write-UpdateLockFile {
    param([string]$LockPath)
    $startFt = ""
    try {
        $startFt = "$((Get-Process -Id $PID).StartTime.ToFileTimeUtc())"
    } catch { }
    $lockObj = [ordered]@{
        pid            = $PID
        start_time_utc = $startFt
    }
    ($lockObj | ConvertTo-Json -Depth 2) | Set-Content -LiteralPath $LockPath -Encoding ASCII
}

function Get-AliveUpdateOwnerPid {
    param([string]$StagingDir)
    foreach ($lockName in @("swap.lock", "update.lock")) {
        $lockPath = Join-Path $StagingDir $lockName
        if (-not (Test-Path -LiteralPath $lockPath)) { continue }
        $raw = Get-Content -LiteralPath $lockPath -Raw -ErrorAction SilentlyContinue
        if (-not $raw) { continue }
        $lockObj = $null
        try { $lockObj = $raw | ConvertFrom-Json } catch { continue }
        $ownerPid = 0
        if (-not ($lockObj.pid -and [int]::TryParse("$($lockObj.pid)", [ref]$ownerPid) -and $ownerPid -gt 0)) {
            continue
        }
        if ($ownerPid -eq $PID) { continue }
        $proc = $null
        try {
            $proc = [System.Diagnostics.Process]::GetProcessById($ownerPid)
            if ($proc.HasExited) { continue }
            $expectedFt = [int64]0
            if ($lockObj.start_time_utc -and [int64]::TryParse("$($lockObj.start_time_utc)", [ref]$expectedFt)) {
                $actualFt = $proc.StartTime.ToFileTimeUtc()
                if ($actualFt -eq $expectedFt) { return $ownerPid }
            } else {
                return $ownerPid
            }
        } catch {
            # ArgumentException (not running), InvalidOperationException (exited),
            # or Win32Exception (access denied -> PID reused by another/elevated user).
            continue
        } finally {
            if ($proc) { try { $proc.Dispose() } catch { } }
        }
    }
    return $null
}

function Set-UpdateMarker {
    param(
        [string]$Step,
        [string]$FromVersion = ""
    )
    $markerPath = "$ROOT\.update-in-progress"
    $existingFrom = ""
    $existingStarted = ""
    if (Test-Path -LiteralPath $markerPath) {
        try {
            $prev = Get-Content -LiteralPath $markerPath -Raw | ConvertFrom-Json
            if ($prev.from_version) { $existingFrom = [string]$prev.from_version }
            if ($prev.started_at) { $existingStarted = [string]$prev.started_at }
        } catch { }
    }
    $fromVal = if ($existingFrom) { $existingFrom } elseif ($FromVersion) { $FromVersion } else { Get-LocalVersion }
    $startedVal = if ($existingStarted) { $existingStarted } else { (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ") }
    $obj = [ordered]@{
        step         = $Step
        from_version = $fromVal
        started_at   = $startedVal
    }
    try {
        ($obj | ConvertTo-Json -Depth 3) | Set-Content -LiteralPath $markerPath -Encoding ASCII
    } catch { }
}

function Clear-UpdateMarker {
    $markerPath = "$ROOT\.update-in-progress"
    if (Test-Path -LiteralPath $markerPath) {
        Remove-Item -LiteralPath $markerPath -Force -ErrorAction SilentlyContinue
    }
}

function Warn-IfIncompleteUpdate {
    $markerPath = "$ROOT\.update-in-progress"
    if (-not (Test-Path -LiteralPath $markerPath)) { return }
    $stepLabel = "unknown step"
    try {
        $info = Get-Content -LiteralPath $markerPath -Raw | ConvertFrom-Json
        if ($info.step) { $stepLabel = [string]$info.step }
    } catch { }
    Write-Host ""
    Write-Host "  WARNING: A previous update did not finish (stopped at: $stepLabel)." -ForegroundColor Yellow
    Write-Host "  Run .\manage.ps1 update (or click Resume Update in the launcher) to finish updating dependencies." -ForegroundColor Yellow
    Write-Host ""
}

function Restore-InterruptedPortableUpdate {
    param([string]$StagingDir)
    if (-not (Test-Path -LiteralPath $StagingDir)) { return }

    $alivePid = Get-AliveUpdateOwnerPid -StagingDir $StagingDir
    if ($null -ne $alivePid) {
        Write-Host "ERROR: A Crucible update is currently in progress (PID $alivePid)." -ForegroundColor Red
        Write-Host "  Wait for the running update to finish, then try again." -ForegroundColor Yellow
        exit 1
    }

    $rollbackDir = Join-Path $StagingDir "rollback"
    $statePath = Join-Path $StagingDir "swap-state.json"

    $stateObj = $null
    if (Test-Path -LiteralPath $statePath) {
        try { $stateObj = Get-Content -LiteralPath $statePath -Raw | ConvertFrom-Json } catch { $stateObj = $null }
    }

    if ($stateObj -and "$($stateObj.status)" -eq "committed") {
        Write-Host "  Cleaning up completed previous update staging folder..." -ForegroundColor DarkGray
        Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
        return
    }

    $payloadEntries = @()
    foreach ($rel in ($script:PortablePayloadDirs + $script:PortablePayloadFiles)) {
        if (Test-Path -LiteralPath (Join-Path $rollbackDir $rel)) {
            $payloadEntries += $rel
        }
    }
    $selfDirEntries = @()
    foreach ($rel in $script:PortableSelfDirs) {
        if (Test-Path -LiteralPath (Join-Path $rollbackDir $rel)) {
            $selfDirEntries += $rel
        }
    }
    $selfFileEntries = @()
    foreach ($rel in $script:PortableSelfFiles) {
        if (Test-Path -LiteralPath (Join-Path $rollbackDir $rel)) {
            $selfFileEntries += $rel
        }
    }

    # Only remove brand-new targets that did not exist before the swap (and only
    # when the swap had entered the installing phase). Never delete untouched
    # pre-existing targets that were not yet moved into rollback/.
    $createdTargets = @()
    if ($stateObj -and "$($stateObj.phase)" -eq "installing" -and $stateObj.created_targets) {
        foreach ($t in @($stateObj.created_targets)) {
            $ts = [string]$t
            if ($ts -and ($script:PortablePayloadDirs -contains $ts -or $script:PortablePayloadFiles -contains $ts)) {
                $createdTargets += $ts
            }
        }
    }

    if ($payloadEntries.Count -eq 0 -and $selfDirEntries.Count -eq 0 -and $selfFileEntries.Count -eq 0 -and $createdTargets.Count -eq 0) {
        # Aborted download/extract before any file swap began: clean up leftover staging.
        Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
        return
    }

    Write-Host "  Detected an interrupted previous update - restoring backed-up app files first..." -ForegroundColor Yellow

    # 1. Remove any partial brand-new payload targets that had no pre-existing copy.
    foreach ($rel in $createdTargets) {
        $dstPath = Join-Path $ROOT $rel
        if (Test-Path -LiteralPath $dstPath) {
            Remove-Item -LiteralPath $dstPath -Recurse -Force
        }
    }

    # 2. Restore payload dirs & files from rollback/ using Copy-Item (non-destructive)
    #    so recovery stays 100% idempotent even if power fails again mid-recovery.
    foreach ($rel in $payloadEntries) {
        $bakPath = Join-Path $rollbackDir $rel
        $dstPath = Join-Path $ROOT $rel
        if (Test-Path -LiteralPath $dstPath) {
            Remove-Item -LiteralPath $dstPath -Recurse -Force
        }
        $dstParent = Split-Path -Parent $dstPath
        if ($dstParent -and -not (Test-Path -LiteralPath $dstParent)) {
            New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
        }
        Copy-Item -LiteralPath $bakPath -Destination $dstPath -Recurse -Force
    }

    # 3. Restore self dirs & files in place (never delete live manage.ps1/scripts while running).
    #    Skip during phase=="backing_up": live self files were only being copied into rollback/
    #    and were never modified yet, so a partial rollback/scripts/ must not prune live scripts.
    if (-not ($stateObj -and "$($stateObj.phase)" -eq "backing_up")) {
        foreach ($rel in $selfDirEntries) {
            $bakPath = Join-Path $rollbackDir $rel
            $dstPath = Join-Path $ROOT $rel
            Sync-DirectoryInPlace -SourceDir $bakPath -DestDir $dstPath
        }
        foreach ($rel in $selfFileEntries) {
            $bakPath = Join-Path $rollbackDir $rel
            $dstPath = Join-Path $ROOT $rel
            Copy-Item -LiteralPath $bakPath -Destination $dstPath -Force
        }
    }

    Remove-Item -LiteralPath $StagingDir -Recurse -Force -ErrorAction SilentlyContinue
    Clear-UpdateMarker
    Write-Host "  Previous version restored from interrupted update." -ForegroundColor Green
}

function Update-PortableRelease {
    # Downloads the latest Crucible-vX.Y.Z-windows-portable.zip from GitHub
    # Releases (or a local zip via CRUCIBLE_UPDATE_ZIP for offline testing),
    # verifies its SHA-256 checksum, extracts safely, and atomically swaps ONLY
    # an explicit allowlist of app-owned files with rollback on failure so user
    # data (data/, dataset_manager.db*, backups/, .env, models/, models_cache/,
    # venv/, python/) is never modified.
    if ($env:CRUCIBLE_SELF_UPDATED -eq "1") {
        Write-Host "  App files already updated before script handoff - continuing." -ForegroundColor DarkGray
        return
    }

    $stagingDir = "$ROOT\.update-staging"
    Restore-InterruptedPortableUpdate -StagingDir $stagingDir
    $localVer = Get-LocalVersion
    if (Test-Path $stagingDir) { Remove-Item -Recurse -Force $stagingDir }
    New-Item -ItemType Directory -Path $stagingDir -Force | Out-Null
    $updateLockPath = Join-Path $stagingDir "update.lock"
    Write-UpdateLockFile -LockPath $updateLockPath

    $prevProgress = $ProgressPreference
    try {
        $zipPath = $null
        $expectedHash = $null
        $requireChecksum = $true

        if ($env:CRUCIBLE_UPDATE_ZIP -and (Test-Path $env:CRUCIBLE_UPDATE_ZIP)) {
            Write-Host "  Using local update archive: $($env:CRUCIBLE_UPDATE_ZIP)" -ForegroundColor DarkGray
            $zipPath = $env:CRUCIBLE_UPDATE_ZIP
            $shaFile = "$zipPath.sha256"
            if (Test-Path $shaFile) {
                $shaText = (Get-Content -LiteralPath $shaFile -Raw).Trim()
                if ($shaText -match "\b([0-9a-fA-F]{64})\b") {
                    $expectedHash = $Matches[1].ToLowerInvariant()
                } else {
                    Write-Host "ERROR: Local SHA-256 file is malformed: $shaFile" -ForegroundColor Red
                    exit 1
                }
            } else {
                $requireChecksum = $false
                Write-Host "  WARNING: No local .sha256 sidecar found - skipping checksum check." -ForegroundColor Yellow
            }
        } else {
            Write-Host "  Checking GitHub Releases (current: v$localVer)..." -ForegroundColor DarkGray
            $headers = @{ "User-Agent" = "Crucible-Launcher"; "Accept" = "application/vnd.github+json" }
            try {
                [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
                $release = Invoke-RestMethod -Uri "https://api.github.com/repos/Blandmarrow/Crucible/releases/latest" `
                    -Headers $headers -TimeoutSec 20 -ErrorAction Stop
            } catch {
                Write-Host "ERROR: Could not check GitHub Releases: $($_.Exception.Message)" -ForegroundColor Red
                exit 1
            }

            $latestTag = "$($release.tag_name)".Trim()
            if (-not $latestTag) {
                Write-Host "ERROR: GitHub Releases returned no tag name." -ForegroundColor Red
                exit 1
            }
            if ((Compare-SemVer $localVer $latestTag) -ge 0 -and $env:CRUCIBLE_FORCE_UPDATE -ne "1") {
                Write-Host "  Already on the latest release (v$localVer)." -ForegroundColor Green
                return
            }

            $zipAsset = $release.assets | Where-Object { $_.name -match "^Crucible-.*-windows-portable\.zip$" } | Select-Object -First 1
            if (-not $zipAsset) {
                Write-Host "ERROR: Release $latestTag does not include a Windows portable zip asset yet." -ForegroundColor Red
                Write-Host "  Wait a couple of minutes for the release build to finish, then try again." -ForegroundColor Yellow
                exit 1
            }

            $shaAsset = $release.assets | Where-Object { $_.name -eq "$($zipAsset.name).sha256" } | Select-Object -First 1
            if (-not $shaAsset) {
                Write-Host "ERROR: Release $latestTag is missing its SHA-256 checksum file ($($zipAsset.name).sha256)." -ForegroundColor Red
                Write-Host "  Refusing to install an unverified archive. Wait a moment and retry." -ForegroundColor Yellow
                exit 1
            }

            # Suppress PS5.1 progress bar or Invoke-WebRequest slows downloads dramatically.
            $ProgressPreference = "SilentlyContinue"
            $shaPath = Join-Path $stagingDir $shaAsset.name
            Invoke-WebRequest -Uri $shaAsset.browser_download_url -OutFile $shaPath -Headers $headers -UseBasicParsing -ErrorAction Stop
            $shaText = (Get-Content -LiteralPath $shaPath -Raw).Trim()
            if ($shaText -match "\b([0-9a-fA-F]{64})\b") {
                $expectedHash = $Matches[1].ToLowerInvariant()
            } else {
                Write-Host "ERROR: Release SHA-256 file is malformed. Aborting update." -ForegroundColor Red
                exit 1
            }

            $zipPath = Join-Path $stagingDir $zipAsset.name
            Write-Host "  Downloading $($zipAsset.name)..." -ForegroundColor Yellow
            Invoke-WebRequest -Uri $zipAsset.browser_download_url -OutFile $zipPath -Headers $headers -UseBasicParsing -ErrorAction Stop
            $ProgressPreference = $prevProgress
        }

        if ($requireChecksum -or $expectedHash) {
            if (-not $expectedHash) {
                Write-Host "ERROR: Missing expected SHA-256 checksum. Aborting update." -ForegroundColor Red
                exit 1
            }
            Write-Host "  Verifying SHA-256 checksum..." -ForegroundColor DarkGray
            $actualHash = (Get-FileHash -LiteralPath $zipPath -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($actualHash -ne $expectedHash) {
                Write-Host "ERROR: Downloaded archive failed SHA-256 verification." -ForegroundColor Red
                Write-Host "  Expected: $expectedHash" -ForegroundColor Red
                Write-Host "  Actual:   $actualHash" -ForegroundColor Red
                exit 1
            }
            Write-Host "  Checksum verified." -ForegroundColor Green
        }

        $extractDir = Join-Path $stagingDir "extracted"
        Write-Host "  Extracting archive..." -ForegroundColor Yellow
        Expand-ZipSafely -ZipPath $zipPath -DestinationPath $extractDir

        # Handle archives nested under a single top-level Crucible/ directory.
        $srcRoot = $extractDir
        if (Test-Path (Join-Path $extractDir "Crucible\backend\version.py")) {
            $srcRoot = Join-Path $extractDir "Crucible"
        }
        if (-not (Test-Path (Join-Path $srcRoot "backend\version.py"))) {
            Write-Host "ERROR: Archive does not look like a valid Crucible portable package." -ForegroundColor Red
            exit 1
        }

        # Preserve local bundled python metadata in .portable since python/ is not replaced.
        $oldPortablePath = Join-Path $ROOT ".portable"
        $oldPortableMeta = $null
        if (Test-Path $oldPortablePath) {
            try { $oldPortableMeta = Get-Content -LiteralPath $oldPortablePath -Raw | ConvertFrom-Json } catch { $oldPortableMeta = $null }
        }

        $selfHashBefore = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash

        # Rollback swap:
        # 1. Move payload targets aside into rollback/ and COPY self/launcher targets
        #    (scripts/, manage.ps1, Crucible.bat) into rollback/ so Crucible.bat,
        #    manage.ps1 and launcher.ps1 stay runnable even if power fails mid-swap.
        # 2. Install new payload targets first, then update self/launcher targets LAST.
        # 3. Record swap-state.json + swap.lock so Start/Launcher/Update can recover
        #    cleanly after a hard crash and Cancel/Close is blocked with zero race.
        $rollbackDir = Join-Path $stagingDir "rollback"
        $statePath = Join-Path $stagingDir "swap-state.json"
        $lockPath = Join-Path $stagingDir "swap.lock"
        New-Item -ItemType Directory -Path $rollbackDir -Force | Out-Null

        # Skip rewriting Crucible.bat when identical so 'Crucible.bat update'
        # does not rewrite the batch file cmd.exe is currently executing.
        $skipBat = $false
        $srcBat = Join-Path $srcRoot "Crucible.bat"
        $dstBat = Join-Path $ROOT "Crucible.bat"
        if ((Test-Path -LiteralPath $srcBat) -and (Test-Path -LiteralPath $dstBat)) {
            $srcBatHash = (Get-FileHash -LiteralPath $srcBat -Algorithm SHA256).Hash
            $dstBatHash = (Get-FileHash -LiteralPath $dstBat -Algorithm SHA256).Hash
            if ($srcBatHash -eq $dstBatHash) { $skipBat = $true }
        }

        $plannedPayload = @()
        foreach ($rel in ($script:PortablePayloadDirs + $script:PortablePayloadFiles)) {
            if (Test-Path -LiteralPath (Join-Path $srcRoot $rel)) {
                $plannedPayload += $rel
            }
        }
        $archiveVer = "unknown"
        $srcVerFile = Join-Path $srcRoot "backend\version.py"
        if (Test-Path -LiteralPath $srcVerFile) {
            $svTxt = Get-Content -LiteralPath $srcVerFile -Raw -ErrorAction SilentlyContinue
            if ($svTxt -match '__version__\s*=\s*"([^"]+)"') { $archiveVer = $Matches[1].Trim() }
        }
        $swapState = [ordered]@{
            status          = "swapping"
            phase           = "backing_up"
            from_version    = $localVer
            to_version      = $archiveVer
            created_targets = @()
        }
        Write-UpdateLockFile -LockPath $lockPath
        ($swapState | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $statePath -Encoding ASCII
        Set-UpdateMarker -Step "files" -FromVersion $localVer

        $movedPayload = New-Object System.Collections.ArrayList
        $copiedSelfDirs = New-Object System.Collections.ArrayList
        $copiedSelfFiles = New-Object System.Collections.ArrayList
        $installedPayload = New-Object System.Collections.ArrayList
        $updatedSelfDirs = New-Object System.Collections.ArrayList
        $updatedSelfFiles = New-Object System.Collections.ArrayList
        $swapRolledBackCleanly = $false

        Write-Host "  Swapping app files (do not cancel)..." -ForegroundColor Yellow
        try {
            # Phase 1a: move existing payload targets aside into rollback/
            foreach ($rel in ($script:PortablePayloadDirs + $script:PortablePayloadFiles)) {
                $srcPath = Join-Path $srcRoot $rel
                if (-not (Test-Path -LiteralPath $srcPath)) { continue }
                $dstPath = Join-Path $ROOT $rel
                if (Test-Path -LiteralPath $dstPath) {
                    $bakPath = Join-Path $rollbackDir $rel
                    $bakParent = Split-Path -Parent $bakPath
                    if ($bakParent -and -not (Test-Path -LiteralPath $bakParent)) {
                        New-Item -ItemType Directory -Path $bakParent -Force | Out-Null
                    }
                    Move-Item -LiteralPath $dstPath -Destination $bakPath -Force
                    [void]$movedPayload.Add($rel)
                }
            }

            # Phase 1b: copy existing self/launcher targets into rollback/ (keep live copies on disk)
            foreach ($relDir in $script:PortableSelfDirs) {
                $srcDir = Join-Path $srcRoot $relDir
                $dstDir = Join-Path $ROOT $relDir
                if ((Test-Path -LiteralPath $srcDir) -and (Test-Path -LiteralPath $dstDir)) {
                    $bakDir = Join-Path $rollbackDir $relDir
                    Copy-Item -LiteralPath $dstDir -Destination $bakDir -Recurse -Force
                    [void]$copiedSelfDirs.Add($relDir)
                }
            }
            foreach ($relFile in $script:PortableSelfFiles) {
                if ($skipBat -and $relFile -eq "Crucible.bat") { continue }
                $srcFile = Join-Path $srcRoot $relFile
                $dstFile = Join-Path $ROOT $relFile
                if ((Test-Path -LiteralPath $srcFile) -and (Test-Path -LiteralPath $dstFile)) {
                    $bakFile = Join-Path $rollbackDir $relFile
                    Copy-Item -LiteralPath $dstFile -Destination $bakFile -Force
                    [void]$copiedSelfFiles.Add($relFile)
                }
            }

            # Record brand-new payload targets (absent from rollback/) ONLY after
            # Phase 1 backup is complete, so a Phase-1 crash never deletes untouched live dirs.
            $createdTargets = @()
            foreach ($rel in $plannedPayload) {
                if ($movedPayload -notcontains $rel) {
                    $createdTargets += $rel
                }
            }
            $swapState.phase = "installing"
            $swapState.created_targets = $createdTargets
            ($swapState | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $statePath -Encoding ASCII

            # Phase 2a: install new payload directories & files
            foreach ($relDir in $script:PortablePayloadDirs) {
                $srcDir = Join-Path $srcRoot $relDir
                if (-not (Test-Path -LiteralPath $srcDir)) { continue }
                $dstDir = Join-Path $ROOT $relDir
                $dstParent = Split-Path -Parent $dstDir
                if ($dstParent -and -not (Test-Path -LiteralPath $dstParent)) {
                    New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
                }
                [void]$installedPayload.Add($relDir)
                Copy-Item -LiteralPath $srcDir -Destination $dstDir -Recurse -Force
            }

            foreach ($relFile in $script:PortablePayloadFiles) {
                $srcFile = Join-Path $srcRoot $relFile
                if (-not (Test-Path -LiteralPath $srcFile)) { continue }
                $dstFile = Join-Path $ROOT $relFile
                $dstParent = Split-Path -Parent $dstFile
                if ($dstParent -and -not (Test-Path -LiteralPath $dstParent)) {
                    New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
                }
                [void]$installedPayload.Add($relFile)
                Copy-Item -LiteralPath $srcFile -Destination $dstFile -Force
            }

            # Keep .portable's python_version/python_tag aligned with local python/
            if ($oldPortableMeta -and (Test-Path -LiteralPath $oldPortablePath)) {
                try {
                    $newMeta = Get-Content -LiteralPath $oldPortablePath -Raw | ConvertFrom-Json
                    if ($oldPortableMeta.python_version) { $newMeta.python_version = $oldPortableMeta.python_version }
                    if ($oldPortableMeta.python_tag) { $newMeta.python_tag = $oldPortableMeta.python_tag }
                    ($newMeta | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $oldPortablePath -Encoding ASCII
                } catch { }
            }

            # Phase 2b: update self/launcher directories & files LAST
            foreach ($relDir in $script:PortableSelfDirs) {
                $srcDir = Join-Path $srcRoot $relDir
                if (-not (Test-Path -LiteralPath $srcDir)) { continue }
                $dstDir = Join-Path $ROOT $relDir
                [void]$updatedSelfDirs.Add($relDir)
                Sync-DirectoryInPlace -SourceDir $srcDir -DestDir $dstDir
            }
            foreach ($relFile in $script:PortableSelfFiles) {
                if ($skipBat -and $relFile -eq "Crucible.bat") { continue }
                $srcFile = Join-Path $srcRoot $relFile
                if (-not (Test-Path -LiteralPath $srcFile)) { continue }
                $dstFile = Join-Path $ROOT $relFile
                [void]$updatedSelfFiles.Add($relFile)
                Copy-Item -LiteralPath $srcFile -Destination $dstFile -Force
            }

            # Mark committed BEFORE removing staging so a crash right here will not
            # unnecessarily revert a finished upgrade on the next launch.
            $swapState.status = "committed"
            $swapState.phase = "committed"
            ($swapState | ConvertTo-Json -Depth 4) | Set-Content -LiteralPath $statePath -Encoding ASCII
            if (Test-Path -LiteralPath $lockPath) { Remove-Item -LiteralPath $lockPath -Force -ErrorAction SilentlyContinue }
            Write-Host "  File swap complete." -ForegroundColor DarkGray
        } catch {
            Write-Host "ERROR: Failed while swapping app files ($($_.Exception.Message)). Rolling back..." -ForegroundColor Red
            if (Test-Path -LiteralPath $lockPath) { Remove-Item -LiteralPath $lockPath -Force -ErrorAction SilentlyContinue }
            $rollbackHadError = $false
            foreach ($rel in $installedPayload) {
                $dstPath = Join-Path $ROOT $rel
                if (Test-Path -LiteralPath $dstPath) {
                    try { Remove-Item -LiteralPath $dstPath -Recurse -Force } catch { $rollbackHadError = $true }
                }
            }
            foreach ($rel in $movedPayload) {
                $bakPath = Join-Path $rollbackDir $rel
                $dstPath = Join-Path $ROOT $rel
                if (Test-Path -LiteralPath $bakPath) {
                    try {
                        if (Test-Path -LiteralPath $dstPath) {
                            Remove-Item -LiteralPath $dstPath -Recurse -Force
                        }
                        $dstParent = Split-Path -Parent $dstPath
                        if ($dstParent -and -not (Test-Path -LiteralPath $dstParent)) {
                            New-Item -ItemType Directory -Path $dstParent -Force | Out-Null
                        }
                        # Non-destructive copy keeps rollback/ intact if another target fails.
                        Copy-Item -LiteralPath $bakPath -Destination $dstPath -Recurse -Force
                    } catch { $rollbackHadError = $true }
                }
            }
            foreach ($relDir in $updatedSelfDirs) {
                if ($copiedSelfDirs -contains $relDir) {
                    try {
                        Sync-DirectoryInPlace -SourceDir (Join-Path $rollbackDir $relDir) -DestDir (Join-Path $ROOT $relDir)
                    } catch { $rollbackHadError = $true }
                }
            }
            foreach ($relFile in $updatedSelfFiles) {
                if ($copiedSelfFiles -contains $relFile) {
                    try {
                        Copy-Item -LiteralPath (Join-Path $rollbackDir $relFile) -Destination (Join-Path $ROOT $relFile) -Force
                    } catch { $rollbackHadError = $true }
                }
            }
            $swapRolledBackCleanly = (-not $rollbackHadError)
            if ($swapRolledBackCleanly) {
                Clear-UpdateMarker
                Write-Host "  Previous version restored. Make sure Crucible is stopped and retry." -ForegroundColor Yellow
            } else {
                Write-Host "  WARNING: Rollback encountered locked files. Recovery backup was kept and will retry on next launch." -ForegroundColor Red
            }
            exit 1
        }

        $newVer = Get-LocalVersion
        Write-Host "  Updated app files: v$localVer -> v$newVer" -ForegroundColor Green

        $selfHashAfter = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash
        if ($selfHashBefore -ne $selfHashAfter) {
            Write-Host "  manage.ps1 was updated - restarting with the new version..." -ForegroundColor Yellow
            if (Test-Path $stagingDir) { Remove-Item -Recurse -Force $stagingDir -ErrorAction SilentlyContinue }
            $psHost = (Get-Process -Id $PID).Path
            if (-not $psHost) { $psHost = "powershell" }
            $hadSelf = Test-Path Env:CRUCIBLE_SELF_UPDATED
            $prevSelf = $env:CRUCIBLE_SELF_UPDATED
            $env:CRUCIBLE_SELF_UPDATED = "1"
            try {
                & $psHost -ExecutionPolicy Bypass -NoProfile -File $PSCommandPath update
                $handoffCode = $LASTEXITCODE
            } finally {
                if ($hadSelf) { $env:CRUCIBLE_SELF_UPDATED = $prevSelf } else { Remove-Item Env:CRUCIBLE_SELF_UPDATED -ErrorAction SilentlyContinue }
            }
            exit $handoffCode
        }
    } finally {
        $ProgressPreference = $prevProgress
        $keepStagingForRecovery = $false
        $stateCheckPath = Join-Path $stagingDir "swap-state.json"
        if (Test-Path -LiteralPath $stateCheckPath) {
            try {
                $sc = Get-Content -LiteralPath $stateCheckPath -Raw | ConvertFrom-Json
                if ("$($sc.status)" -eq "swapping" -and (-not $swapRolledBackCleanly)) {
                    $keepStagingForRecovery = $true
                }
            } catch { }
        }
        if (-not $keepStagingForRecovery -and (Test-Path $stagingDir)) {
            Remove-Item -Recurse -Force $stagingDir -ErrorAction SilentlyContinue
        } elseif ($keepStagingForRecovery -and (Test-Path -LiteralPath $updateLockPath)) {
            Remove-Item -LiteralPath $updateLockPath -Force -ErrorAction SilentlyContinue
        }
    }
}

function Test-NodeVersion {
    param([string]$Version)
    if ($Version -notmatch "^v?(\d+)\.(\d+)") { return $false }
    $maj = [int]$Matches[1]; $min = [int]$Matches[2]
    return (($maj -eq 20 -and $min -ge 19) -or ($maj -eq 22 -and $min -ge 12) -or $maj -ge 23)
}

function Assert-NodeVersion {
    # For the paths that run npm without going through setup's installer (update,
    # dev, start's rebuild): stop with the fix rather than let npm/Vite fail opaquely.
    if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
        Write-Host "ERROR: Node.js $($script:NodeRequirement) is required, but node was not found." -ForegroundColor Red
        Write-Host "  Run .\manage.ps1 setup to install it, or get it from https://nodejs.org/" -ForegroundColor Cyan
        exit 1
    }
    $nodeVer = "$(node --version)".Trim()
    if (-not (Test-NodeVersion $nodeVer)) {
        Write-Host "ERROR: Node.js $($script:NodeRequirement) is required, but found $nodeVer." -ForegroundColor Red
        Write-Host "  Run .\manage.ps1 setup to install it, or get it from https://nodejs.org/" -ForegroundColor Cyan
        exit 1
    }
}

function Install-Deps {
    # --- Python ---
    Write-Host "[1/2] Checking Python..." -ForegroundColor Yellow
    $pythonOk = $false

    $portablePy = "$ROOT\python\python.exe"
    if (Test-Path $portablePy) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try { $ver = & $portablePy --version 2>&1 } catch { $ver = $null } finally { $ErrorActionPreference = $prevEap }
        if ($LASTEXITCODE -eq 0 -and "$ver" -match "Python (\d+)\.(\d+)") {
            $maj = [int]$Matches[1]; $min = [int]$Matches[2]
            if (($maj -gt 3 -or ($maj -eq 3 -and $min -ge 12)) -and ("$ver" -notmatch "(a|b|rc)\d+")) {
                Write-Host "  Found bundled portable Python: $ver" -ForegroundColor Green
                $script:PythonExe = $portablePy
                $pythonOk = $true
            }
        }
    }

    if (-not $pythonOk) {
        foreach ($cmd in @("python", "python3", "py")) {
            if (-not (Get-Command $cmd -ErrorAction SilentlyContinue)) { continue }
            try { $ver = & $cmd --version 2>&1 } catch { continue }
            if ($LASTEXITCODE -eq 0 -and "$ver" -match "Python (\d+)\.(\d+)") {
                $maj = [int]$Matches[1]; $min = [int]$Matches[2]
                if ($maj -gt 3 -or ($maj -eq 3 -and $min -ge 12)) {
                    if ("$ver" -match "(a|b|rc)\d+") {
                        # Pre-release versions have no wheels for scipy/torch/numpy yet
                        Write-Host "  Found $ver - pre-release Python is not supported; use a stable 3.12+ release." -ForegroundColor Yellow
                    } else {
                        Write-Host "  Found: $ver" -ForegroundColor Green
                        $script:PythonExe = $cmd
                        $pythonOk = $true
                        break
                    }
                } else {
                    Write-Host "  Found $ver - 3.12+ is required." -ForegroundColor Yellow
                }
            }
        }
    }

    if (-not $pythonOk) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host "  Python 3.12+ is required but not found." -ForegroundColor Yellow
            Write-Host "  Source: https://www.python.org/ (via winget - Python 3.12)" -ForegroundColor DarkGray
            if (-not (Read-Consent -Prompt "  Install Python 3.12? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_PREREQS")) {
                Write-Host "  Install Python 3.12+ manually from: https://www.python.org/downloads/" -ForegroundColor Cyan
                exit 1
            }
            Write-Host "  Installing Python 3.12 via winget (user scope, no admin needed)..." -ForegroundColor Yellow
            winget install --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -eq 0) {
                $env:PATH = [System.Environment]::GetEnvironmentVariable("PATH", "User") + ";" + [System.Environment]::GetEnvironmentVariable("PATH", "Machine")
                # Use py -3.12 to resolve the exact executable that was just installed,
                # bypassing any pre-release Python that may be first in PATH.
                # Both 2>&1 calls below run with $ErrorActionPreference dropped: PS5.1
                # wraps a native command's REDIRECTED stderr in a NativeCommandError that
                # the file-scope "Stop" makes terminating (PM-019). `py -3.12` prints
                # "Python 3.12 not found!" there whenever the launcher has not yet picked
                # up the install winget just made - which is precisely the case the
                # $LASTEXITCODE check and the Get-Command fallback below exist to handle,
                # so an abort here would defeat its own recovery path.
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                try {
                    $pyExe = $null
                    if (Get-Command py -ErrorAction SilentlyContinue) {
                        $pyPath = & py -3.12 -c "import sys; print(sys.executable)" 2>&1
                        if ($LASTEXITCODE -eq 0 -and (Test-Path "$pyPath")) { $pyExe = "$pyPath" }
                    }
                    if (-not $pyExe) {
                        $pyCmd = Get-Command python -ErrorAction SilentlyContinue
                        $pyPath = if ($pyCmd) { $pyCmd.Source } else { $null }
                        if ($pyPath) { $pyExe = $pyPath }
                    }
                    if ($pyExe) {
                        $script:PythonExe = $pyExe
                        $ver = & $pyExe --version 2>&1
                    }
                } finally {
                    $ErrorActionPreference = $prevEap
                }
                if ($pyExe) {
                    Write-Host "  Installed: $ver" -ForegroundColor Green
                } else {
                    Write-Host "  Python installed. Please restart your terminal and re-run setup." -ForegroundColor Yellow
                    exit 1
                }
            } else {
                Write-Host "ERROR: winget install failed. Install Python 3.12+ from:" -ForegroundColor Red
                Write-Host "  https://www.python.org/downloads/" -ForegroundColor Cyan
                exit 1
            }
        } else {
            Write-Host "ERROR: Python 3.12+ not found and winget is unavailable." -ForegroundColor Red
            Write-Host "  Install Python 3.12+ from: https://www.python.org/downloads/" -ForegroundColor Cyan
            exit 1
        }
    }

    # --- Node.js ---
    Write-Host "[2/2] Checking Node.js..." -ForegroundColor Yellow
    if (Test-HasPrebuiltFrontend) {
        Write-Host "  Pre-built frontend included (portable) - Node.js not required." -ForegroundColor Green
        return
    }
    $nodeOk = $false

    if (Get-Command node -ErrorAction SilentlyContinue) {
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $nodeVer = & node --version 2>&1
            $nodeCode = $LASTEXITCODE
        } finally {
            $ErrorActionPreference = $prevEap
        }
        if ($nodeCode -eq 0 -and "$nodeVer" -match "v\d+\.\d+") {
            if (Test-NodeVersion ("$nodeVer".Trim())) {
                Write-Host "  Found: Node $nodeVer" -ForegroundColor Green
                $nodeOk = $true
            } else {
                Write-Host "  Found Node $nodeVer - $($script:NodeRequirement) is required." -ForegroundColor Yellow
            }
        }
    }

    if (-not $nodeOk) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host "  Node.js $($script:NodeRequirement) is required but not found." -ForegroundColor Yellow
            Write-Host "  Source: https://nodejs.org/ (via winget - Node.js LTS)" -ForegroundColor DarkGray
            if (-not (Read-Consent -Prompt "  Install Node.js LTS? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_PREREQS")) {
                Write-Host "  Install Node.js $($script:NodeRequirement) manually from: https://nodejs.org/" -ForegroundColor Cyan
                exit 1
            }
            Write-Host "  Installing Node.js LTS via winget (user scope, no admin needed)..." -ForegroundColor Yellow
            winget install --id OpenJS.NodeJS.LTS --scope user --silent --accept-package-agreements --accept-source-agreements
            if ($LASTEXITCODE -eq 0) {
                $env:PATH = [System.Environment]::GetEnvironmentVariable("PATH", "User") + ";" + [System.Environment]::GetEnvironmentVariable("PATH", "Machine")
                $prevEap = $ErrorActionPreference
                $ErrorActionPreference = "Continue"
                try {
                    $nodeVer = & node --version 2>&1
                    $nodeCode = $LASTEXITCODE
                } finally {
                    $ErrorActionPreference = $prevEap
                }
                if ($nodeCode -eq 0 -and (Test-NodeVersion ("$nodeVer".Trim()))) {
                    Write-Host "  Installed: Node $nodeVer" -ForegroundColor Green
                } elseif ($nodeCode -eq 0) {
                    # winget succeeded, but an older node.exe earlier on PATH still wins.
                    Write-Host "ERROR: Node.js LTS was installed, but $nodeVer is still first on PATH." -ForegroundColor Red
                    Write-Host "  Remove or upgrade that Node.js to $($script:NodeRequirement), then re-run setup." -ForegroundColor Cyan
                    exit 1
                } else {
                    Write-Host "  Node.js installed. Please restart your terminal and re-run setup." -ForegroundColor Yellow
                    exit 1
                }
            } else {
                Write-Host "ERROR: winget install failed. Install Node.js $($script:NodeRequirement) from:" -ForegroundColor Red
                Write-Host "  https://nodejs.org/" -ForegroundColor Cyan
                exit 1
            }
        } else {
            Write-Host "ERROR: Node.js $($script:NodeRequirement) not found and winget is unavailable." -ForegroundColor Red
            Write-Host "  Install Node.js $($script:NodeRequirement) from: https://nodejs.org/" -ForegroundColor Cyan
            exit 1
        }
    }
}

function Activate-Venv {
    & "$ROOT\venv\Scripts\Activate.ps1"
}

function Get-BestCudaTag {
    # Returns the newest PyTorch CUDA wheel tag (e.g. "cu130") that the driver's
    # CUDA version supports, by querying the live wheel index at
    # download.pytorch.org. Returns "" if the index was reached but nothing
    # suitable <= driver exists, and $null if the index could not be fetched
    # (caller should fall back to the built-in table).
    #
    # Wheel-tag convention (matches PyTorch's own naming): the last digit is the
    # CUDA minor, the preceding digits the major - cu128 -> 12.8, cu130 -> 13.0.
    # PyTorch 2.7+ requires CUDA 12.6+, so tags below cu126 are ignored.
    param([int]$DriverMaj, [int]$DriverMin)
    $driverVer = $DriverMaj * 100 + $DriverMin
    $html = $null
    try {
        $html = (Invoke-WebRequest -Uri "https://download.pytorch.org/whl/" `
                 -UseBasicParsing -TimeoutSec 10 -ErrorAction Stop).Content
    } catch { return $null }
    if (-not $html) { return $null }

    # Anchor on real directory links (href="cuNNN/") so unrelated substrings
    # like cudnn-cu13 / nvidia-nccl-cu12 don't get mistaken for wheel tags.
    $best = 0; $bestTag = ""
    foreach ($m in [regex]::Matches($html, 'href="cu(\d+)/"')) {
        $num = $m.Groups[1].Value
        if ($num.Length -lt 2) { continue }
        $tmin = [int]$num.Substring($num.Length - 1, 1)
        $tmaj = [int]$num.Substring(0, $num.Length - 1)
        $ver = $tmaj * 100 + $tmin
        if ($ver -le $driverVer -and $ver -ge 1206 -and $ver -gt $best) {
            $best = $ver; $bestTag = "cu$num"
        }
    }
    return $bestTag
}

function Install-TritonWindows {
    # triton is a REAL runtime dependency of sam3 on CUDA, not just an import
    # artifact: sam3/perflib/nms.py and connected_components.py both lazily import
    # triton kernels inside their `.is_cuda` branch, and nms_masks is called on the
    # image inference path. sam3 also imports it unconditionally at module load
    # (sam3/model/edt.py), so without it SAM3 cannot even be imported.
    #
    # torch's Windows wheels never ship triton; torch's Linux wheels pull it in
    # transitively, which is why this only ever bites on Windows. triton-windows
    # is the Windows port. Non-fatal: SAM3 still imports and runs on CPU-only
    # hosts, which never reach a triton code path.
    Write-Host "  Installing triton-windows (required by SAM3 on GPU)..." -ForegroundColor DarkGray
    & "$ROOT\venv\Scripts\python.exe" -m pip install triton-windows --quiet
    if ($LASTEXITCODE -eq 0) {
        Write-Host "  triton-windows installed." -ForegroundColor Green
    } else {
        Write-Host "  WARNING: triton-windows install failed - SAM 3 will fail to load." -ForegroundColor Yellow
        Write-Host "  To retry: .\venv\Scripts\python.exe -m pip install triton-windows" -ForegroundColor DarkGray
    }
    # Don't let a triton failure flip the SAM3 status message below.
    $global:LASTEXITCODE = 0
}

function Warn-IfCpuOnlyTorch {
    # Printed at the very end of setup/update so a CPU-only fallback cannot
    # scroll past unnoticed - it costs an order of magnitude in ML speed and
    # every symptom of it (slow jobs, autocast warnings from sam3) is indirect.
    $cuda = $null
    try {
        $cuda = & "$ROOT\venv\Scripts\python.exe" -c `
            "import torch; print(torch.cuda.is_available())" 2>$null
    } catch { return }
    if ($cuda -eq "True") { return }
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) { return }
    Write-Host ""
    Write-Host "  !! PyTorch is CPU-only, but an NVIDIA GPU is present." -ForegroundColor Yellow
    Write-Host "  !! Captioning, scoring and detection will be extremely slow." -ForegroundColor Yellow
    Write-Host "  !! Re-run this script and answer Y to the GPU PyTorch prompt." -ForegroundColor Yellow
}

function Install-TorchIfNeeded {
    if ($env:CRUCIBLE_GUI_MODE -eq "1" -and $env:CRUCIBLE_OPT_CUDA -eq "0") {
        Write-Host "  GPU PyTorch not selected - skipping CUDA wheel install." -ForegroundColor DarkGray
        return
    }
    # If a CUDA-capable torch is already reachable (e.g. via --system-site-packages
    # from a prior CUDA install) there is nothing to do.
    $hasCuda = $null
    try {
        $hasCuda = & "$ROOT\venv\Scripts\python.exe" -c `
            "import torch; print(torch.cuda.is_available())" 2>$null
    } catch { }
    if ($hasCuda -eq "True") {
        Write-Host "  CUDA-enabled PyTorch already available - skipping." -ForegroundColor Green
        return
    }

    # Try to determine the driver's maximum supported CUDA version via nvidia-smi,
    # which ships with every NVIDIA driver (no CUDA toolkit required).
    if (-not (Get-Command nvidia-smi -ErrorAction SilentlyContinue)) {
        Write-Host "  No NVIDIA GPU detected - PyTorch will be CPU-only." -ForegroundColor DarkGray
        Write-Host "  ML features (captioning, scoring) require an NVIDIA GPU." -ForegroundColor DarkGray
        return
    }

    $nvOut = (& nvidia-smi) | Out-String
    # Drivers 610+ print "CUDA UMD Version: X.Y" where older ones print "CUDA Version: X.Y".
    if ($nvOut -match "CUDA (?:UMD )?Version:\s*(\d+)\.(\d+)") {
        $maj = [int]$Matches[1]; $min = [int]$Matches[2]
        Write-Host "  NVIDIA GPU detected - driver supports CUDA $maj.$min." -ForegroundColor Green

        # Pick the newest wheel the driver supports by querying the live wheel
        # index; fall back to a built-in table if it's unreachable.
        # PyTorch 2.7+ requires CUDA 12.6+ (driver 560.94+ on Windows).
        $tag = Get-BestCudaTag -DriverMaj $maj -DriverMin $min
        if ($null -eq $tag) {
            Write-Host "  Could not reach PyTorch wheel index - using built-in version table." -ForegroundColor DarkGray
            if ($maj -gt 12 -or ($maj -eq 12 -and $min -ge 8)) {
                $tag = "cu128"
            } elseif ($maj -eq 12 -and $min -ge 6) {
                $tag = "cu126"
            } else {
                $tag = $null
            }
        } elseif ($tag -eq "") {
            $tag = $null
        }

        if ($tag) {
            $indexUrl = "https://download.pytorch.org/whl/$tag"
            Write-Host "  PyTorch in this venv is currently CPU-only (or not yet installed)." -ForegroundColor Yellow
            Write-Host "  This installs the CUDA-enabled PyTorch build INTO THE VENV. It is not" -ForegroundColor Yellow
            Write-Host "  the system CUDA toolkit, and an existing CUDA install does not provide" -ForegroundColor Yellow
            Write-Host "  it. Answering N leaves all ML features running on CPU (very slow)." -ForegroundColor Yellow
            Write-Host "  Source: $indexUrl (~2.5 GB)" -ForegroundColor DarkGray
            if (-not (Read-Consent -Prompt "  Install GPU-accelerated PyTorch ($tag)? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_CUDA")) {
                Write-Host "  Skipping GPU PyTorch - CPU-only will be installed via requirements.txt." -ForegroundColor DarkGray
                return
            }
            Write-Host "  Installing PyTorch ($tag) from PyTorch wheel index..." -ForegroundColor Yellow
            # A CPU-only build already in the venv (e.g. 2.12.1+cpu) SATISFIES
            # "torch>=2.7", so a plain install is a silent no-op that still exits 0
            # and the CUDA wheel never lands - the user answers Y, sees a success
            # message, and stays on CPU. Uninstall first so the install is real.
            # torchvision goes too: a +cpu torchvision against a CUDA torch fails
            # at runtime, and sam3/spandrel/timm all pull it in.
            #
            # On a FRESH venv the uninstall always writes to stderr - "WARNING:
            # Skipping torch as it is not installed", because torch is not there
            # yet by definition - and that killed setup outright. Redirecting
            # stderr is what makes PowerShell 5.1 wrap those lines in a
            # NativeCommandError ErrorRecord, and the file-scope "Stop" then makes
            # it terminating before the redirection can discard it, so the old
            # `2>$null` CAUSED the abort rather than suppressing it (nor does one
            # --quiet: it suppresses INFO, not WARNING). Hence no redirect plus
            # the same $ErrorActionPreference drop Reset-Lockfile uses. The
            # install shares the block because a routine pip warning there would
            # abort the same way - and its real outcome is checked below anyway.
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try {
                & "$ROOT\venv\Scripts\python.exe" -m pip uninstall -y torch torchvision --quiet
                & "$ROOT\venv\Scripts\python.exe" -m pip install "torch>=2.7,<2.16" torchvision --index-url $indexUrl --quiet
            } finally {
                $ErrorActionPreference = $prevEap
            }
            # Verify against the interpreter, not $LASTEXITCODE: pip exits 0 in
            # several cases where no usable CUDA build ended up installed.
            $cudaNow = $null
            try {
                $cudaNow = & "$ROOT\venv\Scripts\python.exe" -c `
                    "import torch; print(torch.cuda.is_available())" 2>$null
            } catch { }
            if ($cudaNow -eq "True") {
                Write-Host "  CUDA-enabled PyTorch ($tag) installed." -ForegroundColor Green
            } else {
                Write-Host "  WARNING: PyTorch is still CPU-only - ML features will be very slow." -ForegroundColor Yellow
                Write-Host "  Retry manually: .\venv\Scripts\python.exe -m pip uninstall -y torch torchvision" -ForegroundColor DarkGray
                Write-Host "                  .\venv\Scripts\python.exe -m pip install `"torch>=2.7,<2.16`" torchvision --index-url $indexUrl" -ForegroundColor DarkGray
            }
        } else {
            Write-Host "  CUDA $maj.$min is older than 12.6 - GPU-accelerated PyTorch is not available." -ForegroundColor Yellow
            Write-Host "  CPU-only PyTorch will be installed via requirements.txt." -ForegroundColor DarkGray
            Write-Host "  To enable GPU support, update your NVIDIA driver (560.94+) and re-run setup." -ForegroundColor DarkGray
        }
    } else {
        Write-Host "  Could not parse CUDA version from nvidia-smi - CPU-only PyTorch will be used." -ForegroundColor DarkGray
    }
}

function Build-Frontend {
    Assert-NodeVersion
    Write-Host "Building frontend..." -ForegroundColor Yellow
    Push-Location "$ROOT\frontend"
    npm run build
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: Frontend build failed." -ForegroundColor Red
        Pop-Location
        exit 1
    }
    Pop-Location
    Write-Host "  Frontend built." -ForegroundColor Green
}

# frontend/package-lock.json is tracked, but `npm install` rewrites it on some
# machines (npm major-version differences reorder or reformat the file even when
# the resolved tree is identical). That leaves the working tree permanently
# dirty, and the next `git pull` carrying a real lockfile change aborts with
# "Your local changes would be overwritten by merge". The lock is a generated
# artifact here - update/setup reinstall from it - so discard the local rewrite.
# Scoped to this one path on purpose: any other locally-modified tracked file
# must still stop the pull rather than be silently thrown away.
#
# This helper is best-effort by design: it runs inside the launcher, so a
# failure here must never be worse than the problem it fixes. The whole body is
# wrapped, and $ErrorActionPreference is dropped to Continue for the duration -
# the file-scope "Stop" turns native stderr into a terminating error on
# PowerShell 5.1, and git writes routine warnings there ("unable to find all
# commit-graph files"), which would abort the update over nothing.
function Reset-Lockfile {
    param([switch]$Quiet)

    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { return }
    if (-not (Test-Path "$ROOT\.git")) { return }

    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        # --porcelain prints "XY path", X = index column, Y = worktree column,
        # and nothing at all when the path is clean. Only an unstaged rewrite
        # (Y = M) is npm's; a staged lockfile edit is deliberate, so leave it be
        # - it still blocks the pull, which is right for a real change.
        # 2>&1 turns stderr lines into ErrorRecords; keep only real stdout.
        $out = @(git -C "$ROOT" status --porcelain -- frontend/package-lock.json 2>&1 |
                 Where-Object { $_ -is [string] })
        if ($out.Count -eq 0) { return }
        $status = [string]$out[0]
        if ($status.Length -lt 2 -or $status[1] -ne 'M') { return }

        git -C "$ROOT" checkout -- frontend/package-lock.json 2>&1 | Out-Null
        if ($LASTEXITCODE -eq 0 -and -not $Quiet) {
            Write-Host "  Discarded local npm rewrite of frontend/package-lock.json." -ForegroundColor DarkGray
        }
    } catch {
        # Nothing to do - the pull below will report the real problem.
    } finally {
        $ErrorActionPreference = $prevEap
        # Never leak a non-zero exit code into a caller's $LASTEXITCODE check.
        $global:LASTEXITCODE = 0
    }
}

function Run-Migrations {
    Write-Host "Running database migrations..." -ForegroundColor Yellow
    Push-Location "$ROOT\backend"
    python -m alembic upgrade head
    if ($LASTEXITCODE -ne 0) {
        Write-Host "ERROR: Database migration failed." -ForegroundColor Red
        Pop-Location
        exit 1
    }
    Pop-Location
    Write-Host "  Migrations applied." -ForegroundColor Green
}

# --- Bind address ----------------------------------------------------------
# The API has no authentication, so uvicorn (and the splash, and in dev Vite)
# listen on loopback unless the user opts in: -Lan for one run, CRUCIBLE_HOST in
# the environment or .env for good. scripts\bind_host.py owns that precedence -
# this side only passes --lan through and acts on the answer (GPT-007).
# Never name a variable $host here: it is PowerShell's read-only automatic $Host.
$script:BindHost = "127.0.0.1"
# Where a browser on this machine - and the Vite /api proxy - reaches uvicorn:
# localhost for a loopback or wildcard bind, the address itself otherwise.
$script:BrowseHost = "localhost"
$script:BindMode = "loopback"
# The backend and Vite ports (CRUCIBLE_PORT / CRUCIBLE_VITE_PORT), resolved by
# scripts\bind_host.py in the same --describe call as the host.
$script:Port = 8000
$script:VitePort = 5173

function Invoke-BindHostScript {
    # Runs scripts\bind_host.py with the given extra arguments and returns its
    # stdout lines. Preference dropped as elsewhere (PM-019): a redirected native
    # stderr line must not become a terminating NativeCommandError.
    param([string[]]$ExtraArgs)
    $py = Get-PreferredPython
    $bindArgs = @("$ROOT\scripts\bind_host.py")
    if ($script:LanRequested) { $bindArgs += "--lan" }
    if ($ExtraArgs) { $bindArgs += $ExtraArgs }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = @(& $py @bindArgs 2>$null | Where-Object { $_ -is [string] })
        $code = $LASTEXITCODE
    } catch {
        $out = @()
        $code = 1
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($code -ne 0) { return @() }
    return $out
}

function Resolve-BindHost {
    # One --describe call answers everything the launcher needs, so no loopback
    # test or browse-host rule is copied here.
    $out = @(Invoke-BindHostScript -ExtraArgs @("--describe") | ForEach-Object { ([string]$_).Trim() })
    if ($out.Count -lt 5 -or -not $out[0] -or -not $out[1] -or -not $out[2] -or -not $out[3] -or -not $out[4]) {
        Write-Host "ERROR: could not resolve the bind address or ports (scripts\bind_host.py failed)." -ForegroundColor Red
        # Run it again with stderr visible: a bad CRUCIBLE_PORT is explained there.
        $py = Get-PreferredPython
        $prevEap = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try { & $py "$ROOT\scripts\bind_host.py" --describe 2>&1 | ForEach-Object { Write-Host "  $_" -ForegroundColor Red } } finally { $ErrorActionPreference = $prevEap }
        exit 1
    }
    $script:BindHost = $out[0]
    $script:BrowseHost = $out[1]
    $script:BindMode = $out[2]
    $script:Port = [int]$out[3]
    $script:VitePort = [int]$out[4]
}

function Write-AccessInfo {
    # $Port = the port people browse to, $CommandName = the command to suggest -Lan for.
    param([int]$Port, [string]$CommandName)
    if ($script:BindMode -eq "loopback") {
        Write-Host "LAN access is off (this machine only). For other devices: .\manage.ps1 $CommandName -Lan, or set CRUCIBLE_HOST=0.0.0.0 in .env." -ForegroundColor DarkGray
        return
    }
    $urls = @(Invoke-BindHostScript -ExtraArgs @("--urls", "$Port") | Where-Object { "$_".Trim() -ne "" })
    if ($urls.Count -gt 0) {
        foreach ($url in $urls) { Write-Host "On your network: $("$url".Trim())" -ForegroundColor Green }
    } else {
        Write-Host "Listening on $($script:BindHost) (could not work out this machine's LAN address)." -ForegroundColor Green
    }
    Write-Host "WARNING: LAN access is on and Crucible has no authentication - anyone who can reach it can use it. Only do this on networks you trust." -ForegroundColor Yellow
}

# --- Startup splash --------------------------------------------------------
# `start` is silent for a long stretch before uvicorn answers: migrations, an
# occasional frontend rebuild, then the torch/transformers import chain. A
# stdlib-only placeholder server holds the backend port (8000 by default) for that stretch and serves the
# animated mark, so the browser can be opened straight away on the real URL; it
# is stopped before uvicorn binds, and the page swaps itself for the app on the
# first healthy response. See scripts\splash_server.py.
# Set CRUCIBLE_NO_BROWSER=1 to skip the whole thing.
$script:SplashProcess = $null

function Start-Splash {
    if ($env:CRUCIBLE_NO_BROWSER -eq "1") { return }
    $splash = "$ROOT\scripts\splash_server.py"
    if (-not (Test-Path $splash)) { return }

    $py = Get-PreferredPython

    # Clear first: a sentinel left by a crash would read as "ready" instantly.
    $ready = "$ROOT\.splash-ready"
    if (Test-Path $ready) { Remove-Item $ready -Force -ErrorAction SilentlyContinue }

    try {
        $script:SplashProcess = Start-Process -FilePath $py `
            -ArgumentList @("`"$splash`"", "--host", $script:BindHost, "--port", $script:Port, "--parent-pid", $PID, "--ready-file", "`"$ready`"") `
            -WindowStyle Hidden -PassThru
    } catch {
        $script:SplashProcess = $null
        return
    }

    # Wait for the sentinel, not for a fixed delay: the server writes it from
    # inside its accept loop, so it is proof that requests are actually being
    # answered. A bound socket is not a serving one - anything slow between the
    # two (the stdlib's reverse-DNS lookup at bind time was one, and it is far
    # slower on Windows) would leave the browser holding an accepted connection
    # that never gets a reply: a tab that spins forever on a blank page.
    $waited = 0
    while ((-not (Test-Path $ready)) -and ($waited -lt 100)) {
        if ($script:SplashProcess.HasExited) {
            # Gone already - the port was taken. Stay quiet and leave the browser
            # closed: uvicorn reports that conflict itself further down, and
            # opening a browser onto someone else's server would only muddy it.
            $script:SplashProcess = $null
            return
        }
        Start-Sleep -Milliseconds 100
        $waited++
    }

    if (-not (Test-Path $ready)) {
        # Alive but not serving after 10s. Stop it rather than hand uvicorn a
        # busy port, and start with no splash at all.
        Write-Host "  (splash did not come up - starting without it; open the URL below once ready)" -ForegroundColor DarkGray
        Stop-Splash
        return
    }

    try { Start-Process "http://$($script:BrowseHost):$($script:Port)" | Out-Null } catch {
        Write-Host "  (could not open a browser - open http://$($script:BrowseHost):$($script:Port) yourself)" -ForegroundColor DarkGray
    }
}

function Stop-Splash {
    if (-not $script:SplashProcess) { return }
    try {
        if (-not $script:SplashProcess.HasExited) {
            Stop-Process -Id $script:SplashProcess.Id -Force -ErrorAction SilentlyContinue
        }
    } catch { }
    $script:SplashProcess = $null
    $ready = "$ROOT\.splash-ready"
    if (Test-Path $ready) { Remove-Item $ready -Force -ErrorAction SilentlyContinue }
}

# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

function Cmd-Setup {
    Write-Host ""
    Write-Host "=== Crucible - First-Time Setup ===" -ForegroundColor Cyan
    Write-Host ""

    Restore-InterruptedPortableUpdate -StagingDir "$ROOT\.update-staging"
    Install-Deps

    Write-Host "[3/7] Creating Python virtual environment..." -ForegroundColor Yellow
    $isPortable = Test-IsPortable
    $venvArgs = if ($isPortable) { @("-m", "venv", "$ROOT\venv") } else { @("-m", "venv", "--system-site-packages", "$ROOT\venv") }
    $venvNote = if ($isPortable) { "isolated portable venv" } else { "inherits system ML packages" }
    $script:VenvStatusCache = $null
    if (Test-Path "$ROOT\venv") {
        $venvStatus = Get-VenvStatus
        if ($venvStatus -eq "healthy") {
            Write-Host "  venv already exists, skipping creation." -ForegroundColor DarkGray
        } elseif ($venvStatus -eq "repairable" -and (Repair-MovedVenv)) {
            Write-Host "  Reusing repaired venv ($venvNote)." -ForegroundColor Green
        } else {
            Write-Host "  Existing venv is outdated or broken - recreating with stable Python 3.12+..." -ForegroundColor Yellow
            Remove-Item -Recurse -Force "$ROOT\venv"
            & $script:PythonExe @venvArgs
            if ($LASTEXITCODE -ne 0) {
                Write-Host "ERROR: Failed to create Python virtual environment." -ForegroundColor Red
                exit 1
            }
            Write-Host "  venv created at $ROOT\venv ($venvNote)" -ForegroundColor Green
        }
    } else {
        & $script:PythonExe @venvArgs
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: Failed to create Python virtual environment." -ForegroundColor Red
            exit 1
        }
        Write-Host "  venv created at $ROOT\venv ($venvNote)" -ForegroundColor Green
    }

    Write-Host "[4/7] Installing Python dependencies..." -ForegroundColor Yellow
    & "$ROOT\venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
    # Pre-install a CUDA-enabled PyTorch before the rest of requirements so that
    # packages like open_clip_torch link against the GPU build, not the CPU fallback.
    Install-TorchIfNeeded
    if (-not [System.Console]::IsInputRedirected -and $env:CRUCIBLE_GUI_MODE -ne "1") {
        Write-Host "  Source: https://pypi.org/" -ForegroundColor DarkGray
        Write-Host "  Packages:" -ForegroundColor DarkGray
        Get-Content "$ROOT\backend\requirements.txt" | Where-Object { $_ -notmatch "^\s*#" -and $_.Trim() -ne "" } | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
    }
    if (-not (Read-Consent -Prompt "  Install Python backend dependencies from requirements.txt? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_CORE")) {
        Write-Host "  Skipping Python dependencies." -ForegroundColor DarkGray
    } else {
        & "$ROOT\venv\Scripts\python.exe" -m pip install -r "$ROOT\backend\requirements.txt"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: pip install failed." -ForegroundColor Red
            exit 1
        }
        Write-Host "  Python dependencies installed." -ForegroundColor Green
    }

    Write-Host "[5/7] Installing SAM2 (Segment Anything Model 2)..." -ForegroundColor Yellow
    if (-not (Read-Consent -Prompt "  Download and install SAM2 from GitHub (~50 MB)? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_SAM2")) {
        Write-Host "  Skipping SAM2. Segmentation features will not be available." -ForegroundColor DarkGray
    } else {
        if (Install-Sam2Package) {
            Write-Host "  SAM2 installed." -ForegroundColor Green
        } else {
            Write-Host "  WARNING: SAM2 install failed. Segmentation features will be unavailable." -ForegroundColor Yellow
            Write-Host "  To retry: .\venv\Scripts\python.exe -m pip install https://github.com/facebookresearch/sam2/archive/refs/heads/main.zip pycocotools" -ForegroundColor DarkGray
        }
    }

    Write-Host "[6/7] Installing SAM3 (Segment Anything Model 3)..." -ForegroundColor Yellow
    if (-not (Read-Consent -Prompt "  Download and install SAM3 from GitHub (~50 MB)? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_SAM3")) {
        Write-Host "  Skipping SAM3. SAM 3 text-prompt segmentation will not be available." -ForegroundColor DarkGray
    } else {
        $sam3Ok = Install-Sam3Package
        if ($sam3Ok) { Install-TritonWindows }
        if ($sam3Ok) {
            Write-Host "  SAM3 installed." -ForegroundColor Green
        } else {
            Write-Host "  WARNING: SAM3 install failed. SAM 3 text-prompt segmentation will be unavailable." -ForegroundColor Yellow
            Write-Host "  To retry: .\venv\Scripts\python.exe -m pip install https://github.com/facebookresearch/sam3/archive/refs/heads/main.zip --no-deps; .\venv\Scripts\python.exe -m pip install iopath ftfy pycocotools 'setuptools<81' triton-windows" -ForegroundColor DarkGray
        }
    }
    Write-Host "  NOTE: SAM3 also needs the checkpoint: download sam3.safetensors from https://huggingface.co/1038lab/sam3 into models\sam3\" -ForegroundColor DarkGray

    Write-Host "[7/7] Installing frontend dependencies and building..." -ForegroundColor Yellow
    if (Test-HasPrebuiltFrontend) {
        Write-Host "  Pre-built frontend included (portable) - skipping npm build." -ForegroundColor Green
    } else {
        Push-Location "$ROOT\frontend"
        npm install
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: npm install failed." -ForegroundColor Red
            Pop-Location
            exit 1
        }
        npm run build
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: npm run build failed." -ForegroundColor Red
            Pop-Location
            exit 1
        }
        Pop-Location
        Reset-Lockfile -Quiet
        Write-Host "  Frontend built." -ForegroundColor Green
    }

    if (-not (Test-Path "$ROOT\.env")) {
        Copy-Item "$ROOT\.env.example" "$ROOT\.env"
        Write-Host ""
        Write-Host "  Created .env from .env.example. Edit it to add your HF_TOKEN if you plan to use PaliGemma-2," -ForegroundColor Yellow
        Write-Host "  or set it later from Settings -> API Keys in the running app." -ForegroundColor Yellow
    }

    Clear-UpdateMarker
    Warn-IfCpuOnlyTorch
    Write-Host ""
    Write-Host "=== Setup complete! ===" -ForegroundColor Green
    Write-Host "Run .\manage.ps1 start to launch the app." -ForegroundColor Cyan
    Write-Host ""
}

function Cmd-Start {
    Restore-InterruptedPortableUpdate -StagingDir "$ROOT\.update-staging"
    Warn-IfIncompleteUpdate

    if ((Get-VenvStatus) -eq "repairable") {
        [void](Repair-MovedVenv)
    }

    if (-not (Test-Path "$ROOT\venv\Scripts\Activate.ps1") -or -not (Test-VenvHealthy)) {
        if ($env:CRUCIBLE_GUI_MODE -eq "1") {
            Write-Host "ERROR: Virtual environment is missing or broken. Run Setup first." -ForegroundColor Red
            exit 1
        }
        Write-Host "Virtual environment not found or broken. Running setup first..." -ForegroundColor Yellow
        Cmd-Setup
    }

    Activate-Venv
    Resolve-BindHost

    Write-Host ""
    Write-Host "=== Crucible ===" -ForegroundColor Cyan

    Start-Splash
    try {
        Run-Migrations

        if (-not (Test-HasPrebuiltFrontend)) {
            # Rebuild frontend only if source files are newer than the last build
            $distIndex = "$ROOT\frontend\dist\index.html"
            $needsBuild = -not (Test-Path $distIndex)

            if (-not $needsBuild) {
                $distTime = (Get-Item $distIndex).LastWriteTime
                $changed = Get-ChildItem "$ROOT\frontend" -Recurse -File |
                    Where-Object { $_.FullName -notmatch '\\(node_modules|dist)\\' -and $_.LastWriteTime -gt $distTime }
                if ($changed) { $needsBuild = $true }
            }

            if ($needsBuild) { Build-Frontend }
        }
    } finally {
        # Hand the port over. Has to happen before uvicorn binds, on every way out
        # of the block above - Run-Migrations exits the script on failure. The
        # restart loop below never brings the splash back: a restart is already
        # covered in-app by the TopBar overlay.
        Stop-Splash
    }

    Write-Host ""
    Write-Host "Starting server at http://$($script:BrowseHost):$($script:Port)" -ForegroundColor Green
    Write-AccessInfo -Port $script:Port -CommandName "start"
    Write-Host "Press Ctrl+C to stop." -ForegroundColor DarkGray
    Write-Host ""

    Set-Location "$ROOT"

    # Clean up any stale sentinels from a previous crash
    if (Test-Path "$ROOT\.restart") { Remove-Item "$ROOT\.restart" -Force }
    if (Test-Path "$ROOT\.shutdown") { Remove-Item "$ROOT\.shutdown" -Force }

    $uvicornExit = 0
    :restart_loop while ($true) {
        python -m uvicorn backend.main:app --host $script:BindHost --port $script:Port
        $uvicornExit = $LASTEXITCODE
        if (Test-Path "$ROOT\.restart") {
            Remove-Item "$ROOT\.restart" -Force
            Write-Host ""
            Write-Host "Restarting server..." -ForegroundColor Yellow
            Write-Host ""
        } else {
            break restart_loop
        }
    }

    if (Test-Path "$ROOT\.shutdown") {
        Remove-Item "$ROOT\.shutdown" -Force
        exit 0
    }
    if ($uvicornExit -ne 0) {
        exit $uvicornExit
    }
}

function Cmd-Update {
    Write-Host ""
    Write-Host "=== Crucible - Update ===" -ForegroundColor Cyan
    Write-Host ""

    if ($env:CRUCIBLE_SELF_UPDATED -ne "1") {
        $runningUrl = Test-CrucibleServerRunning
        if ($runningUrl) {
            Write-Host "ERROR: Crucible is currently running at $runningUrl." -ForegroundColor Red
            Write-Host "  Stop the server before updating, then try again." -ForegroundColor Yellow
            exit 1
        }
    }

    Write-Host "[1/6] Updating app files..." -ForegroundColor Yellow
    if (Test-IsPortable) {
        Update-PortableRelease
    } elseif (-not (Get-Command git -ErrorAction SilentlyContinue)) {
        Write-Host "  git not found - skipping pull. Update the files manually if needed." -ForegroundColor DarkGray
    } else {
        # Clear npm's lockfile churn first, or the pull aborts on it.
        Reset-Lockfile

        # PowerShell parses this entire file into an AST before executing a single
        # line, so a pull that rewrites manage.ps1 has no effect on the run that
        # pulled it - the rest of the update silently executes the OLD script, and
        # the user has to run update twice for new logic to apply. Hash the script
        # around the pull and hand off to the new version if it changed.
        $prePullVer = Get-LocalVersion
        $selfHashBefore = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash
        git -C "$ROOT" pull
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: git pull failed. Resolve any conflicts and try again." -ForegroundColor Red
            exit 1
        }
        Set-UpdateMarker -Step "files" -FromVersion $prePullVer
        Write-Host "  Done." -ForegroundColor Green

        $selfHashAfter = (Get-FileHash -LiteralPath $PSCommandPath -Algorithm SHA256).Hash
        if ($selfHashBefore -ne $selfHashAfter) {
            if ($env:CRUCIBLE_SELF_UPDATED -eq "1") {
                # Already handed off once this update; never loop, even if the file
                # somehow keeps changing.
                Write-Host "  manage.ps1 changed again - continuing with the current version." -ForegroundColor DarkGray
            } else {
                Write-Host "  manage.ps1 was updated - restarting with the new version..." -ForegroundColor Yellow
                $hadSelf = Test-Path Env:CRUCIBLE_SELF_UPDATED
                $prevSelf = $env:CRUCIBLE_SELF_UPDATED
                $env:CRUCIBLE_SELF_UPDATED = "1"
                # Re-invoke through the host that is actually running this script
                # (powershell.exe or pwsh.exe) instead of assuming either one.
                $psHost = (Get-Process -Id $PID).Path
                if (-not $psHost) { $psHost = "powershell" }
                try {
                    & $psHost -ExecutionPolicy Bypass -NoProfile -File $PSCommandPath update
                    $handoffCode = $LASTEXITCODE
                } finally {
                    if ($hadSelf) { $env:CRUCIBLE_SELF_UPDATED = $prevSelf } else { Remove-Item Env:CRUCIBLE_SELF_UPDATED -ErrorAction SilentlyContinue }
                }
                exit $handoffCode
            }
        }
    }

    if ((Get-VenvStatus) -eq "repairable") {
        [void](Repair-MovedVenv)
    }

    if (-not (Test-Path "$ROOT\venv\Scripts\Activate.ps1") -or -not (Test-VenvHealthy)) {
        if ($env:CRUCIBLE_GUI_MODE -eq "1") {
            Write-Host "ERROR: Virtual environment is missing or broken. Run Setup first." -ForegroundColor Red
            exit 1
        }
        Write-Host "Virtual environment not found or broken. Running setup first..." -ForegroundColor Yellow
        Cmd-Setup
        Clear-UpdateMarker
        Write-Host ""
        Write-Host "=== Update complete (full setup was run) ===" -ForegroundColor Green
        return
    }

    Activate-Venv

    # Verify the venv Python meets the 3.12+ requirement before continuing.
    # Preference dropped for the probe, as in Cmd-Setup (PM-019). An interpreter broken
    # rather than outdated writes to stderr here, and aborting on a NativeCommandError is
    # a worse report than what follows: $venvPyVer matches no version, the block below is
    # skipped, and the requirements.txt step fails with its own "pip install failed".
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $venvPyVer = & "$ROOT\venv\Scripts\python.exe" --version 2>&1
    } catch {
        # A missing python.exe raises CommandNotFoundException; see Cmd-Setup.
        $venvPyVer = $null
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($venvPyVer -match "Python (\d+)\.(\d+)") {
        $pvMaj = [int]$Matches[1]; $pvMin = [int]$Matches[2]
        $pvPreRelease = "$venvPyVer" -match "(a|b|rc)\d+"
        if ($pvPreRelease -or -not ($pvMaj -gt 3 -or ($pvMaj -eq 3 -and $pvMin -ge 12))) {
            Write-Host ""
            if ($pvPreRelease) {
                Write-Host "ERROR: Pre-release Python ($venvPyVer) is not supported - packages like scipy and torch have no wheels for it." -ForegroundColor Red
            } else {
                Write-Host "ERROR: Python 3.12+ is now required, but your venv uses $venvPyVer." -ForegroundColor Red
            }
            Write-Host "  To fix:" -ForegroundColor Yellow
            Write-Host "  1. Install a stable Python 3.12+ from https://www.python.org/downloads/" -ForegroundColor Cyan
            Write-Host "  2. Delete the venv/ directory: Remove-Item -Recurse -Force venv\" -ForegroundColor Cyan
            Write-Host "  3. Re-run: .\manage.ps1 setup" -ForegroundColor Cyan
            Write-Host ""
            exit 1
        }
    }

    Set-UpdateMarker -Step "python_deps"
    Write-Host "[2/6] Updating Python dependencies..." -ForegroundColor Yellow
    $needAnyPip = ($env:CRUCIBLE_GUI_MODE -ne "1") -or
                  ($env:CRUCIBLE_OPT_CORE -eq "1") -or
                  ($env:CRUCIBLE_OPT_CUDA -eq "1") -or
                  ($env:CRUCIBLE_OPT_SAM2 -eq "1") -or
                  ($env:CRUCIBLE_OPT_SAM3 -eq "1")
    if ($needAnyPip) {
        & "$ROOT\venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
        Install-TorchIfNeeded
    } else {
        Write-Host "  Skipping pip upgrade (no package updates selected)." -ForegroundColor DarkGray
    }
    if (-not [System.Console]::IsInputRedirected -and $env:CRUCIBLE_GUI_MODE -ne "1") {
        Write-Host "  Source: https://pypi.org/" -ForegroundColor DarkGray
        Write-Host "  Packages:" -ForegroundColor DarkGray
        Get-Content "$ROOT\backend\requirements.txt" | Where-Object { $_ -notmatch "^\s*#" -and $_.Trim() -ne "" } | ForEach-Object { Write-Host "    $_" -ForegroundColor DarkGray }
    }
    if (-not (Read-Consent -Prompt "  Update Python backend dependencies from requirements.txt? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_CORE")) {
        Write-Host "  Skipping Python dependencies." -ForegroundColor DarkGray
    } else {
        & "$ROOT\venv\Scripts\python.exe" -m pip install -r "$ROOT\backend\requirements.txt"
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: pip install failed." -ForegroundColor Red
            exit 1
        }
        Write-Host "  Done." -ForegroundColor Green
    }

    Set-UpdateMarker -Step "sam2"
    Write-Host "[3/6] Installing/updating SAM2..." -ForegroundColor Yellow
    if (-not (Read-Consent -Prompt "  Install or update SAM2 from GitHub? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_SAM2")) {
        Write-Host "  Skipping SAM2." -ForegroundColor DarkGray
    } else {
        if (Install-Sam2Package) {
            Write-Host "  SAM2 up to date." -ForegroundColor Green
        } else {
            Write-Host "  WARNING: SAM2 install failed." -ForegroundColor Yellow
        }
    }

    Set-UpdateMarker -Step "sam3"
    Write-Host "[4/6] Installing/updating SAM3..." -ForegroundColor Yellow
    if (-not (Read-Consent -Prompt "  Install or update SAM3 from GitHub? [Y/n]" -GuiEnvVar "CRUCIBLE_OPT_SAM3")) {
        Write-Host "  Skipping SAM3." -ForegroundColor DarkGray
    } else {
        $sam3Ok = Install-Sam3Package
        if ($sam3Ok) { Install-TritonWindows }
        if ($sam3Ok) {
            Write-Host "  SAM3 up to date." -ForegroundColor Green
        } else {
            Write-Host "  WARNING: SAM3 install failed." -ForegroundColor Yellow
        }
    }
    Write-Host "  NOTE: SAM3 also needs the checkpoint: download sam3.safetensors from https://huggingface.co/1038lab/sam3 into models\sam3\" -ForegroundColor DarkGray

    Set-UpdateMarker -Step "frontend_deps"
    Write-Host "[5/6] Updating frontend dependencies..." -ForegroundColor Yellow
    if (Test-HasPrebuiltFrontend) {
        Write-Host "  Pre-built frontend included (portable) - skipping npm install." -ForegroundColor Green
    } else {
        Assert-NodeVersion
        Push-Location "$ROOT\frontend"
        npm install
        if ($LASTEXITCODE -ne 0) {
            Write-Host "ERROR: npm install failed." -ForegroundColor Red
            Pop-Location
            exit 1
        }
        Pop-Location
        # node_modules is already installed; drop any lockfile churn npm just made so
        # the tree is clean for the next pull. This is the prevention - the reset
        # before the pull above only rescues a machine that is already dirty.
        Reset-Lockfile -Quiet
        Write-Host "  Done." -ForegroundColor Green
    }

    Set-UpdateMarker -Step "frontend_build"
    Write-Host "[6/6] Building frontend..." -ForegroundColor Yellow
    if (Test-HasPrebuiltFrontend) {
        Write-Host "  Pre-built frontend included (portable) - skipping build." -ForegroundColor Green
    } else {
        Build-Frontend
    }

    Clear-UpdateMarker
    Warn-IfCpuOnlyTorch
    Write-Host ""
    Write-Host "=== Update complete! ===" -ForegroundColor Green
    Write-Host "Database migrations will run automatically on next start." -ForegroundColor DarkGray
    Write-Host ""
}

function Cmd-Dev {
    Restore-InterruptedPortableUpdate -StagingDir "$ROOT\.update-staging"
    Warn-IfIncompleteUpdate

    if ((Get-VenvStatus) -eq "repairable") {
        [void](Repair-MovedVenv)
    }

    if (-not (Test-Path "$ROOT\venv\Scripts\Activate.ps1") -or -not (Test-VenvHealthy)) {
        Write-Host "Virtual environment not found. Run .\manage.ps1 setup first." -ForegroundColor Red
        exit 1
    }

    Activate-Venv
    Assert-NodeVersion
    Resolve-BindHost

    Push-Location "$ROOT\backend"
    python -m alembic upgrade head
    Pop-Location

    Write-Host "Starting backend on :$($script:Port) and frontend dev server on :$($script:VitePort)..." -ForegroundColor Cyan
    Write-Host "Open http://$($script:BrowseHost):$($script:VitePort) in your browser." -ForegroundColor Green
    Write-AccessInfo -Port $script:VitePort -CommandName "dev"
    Write-Host ""

    if (Test-Path "$ROOT\.restart") { Remove-Item "$ROOT\.restart" -Force }
    if (Test-Path "$ROOT\.shutdown") { Remove-Item "$ROOT\.shutdown" -Force }

    # The backend gets a console window of its own, never a Start-Job. uvicorn's
    # reloader restarts its worker on Windows with CTRL_C_EVENT, which only lands in a
    # process on a real console that has Ctrl+C enabled: inside a job it never arrived,
    # so every reload (a saved .py, or Restart) hung the backend. It cannot share this
    # console either, since that event reaches every process on the console, Vite
    # included (docs/dev/http-edge.md, Dev mode). No restart loop: under --reload,
    # Restart goes through the reloader, not .restart. -NoExit keeps a startup error
    # readable after uvicorn exits.
    $py = "$ROOT\venv\Scripts\python.exe" -replace "'", "''"
    $title = "Crucible backend :$($script:Port)"
    $backendCmd = "`$Host.UI.RawUI.WindowTitle = '$title'; " +
        "& '$py' -m uvicorn backend.main:app --host $($script:BindHost) --port $($script:Port) --reload --reload-dir backend"
    # Inherited by the child at Start-Process, then dropped from the caller's session.
    $env:CRUCIBLE_DEV_RELOAD = "1"
    $backend = Start-Process powershell.exe -WorkingDirectory $ROOT -WindowStyle Minimized -PassThru `
        -ArgumentList @("-NoProfile", "-NoExit", "-ExecutionPolicy", "Bypass", "-Command", $backendCmd)
    Remove-Item Env:CRUCIBLE_DEV_RELOAD -ErrorAction SilentlyContinue
    Write-Host "Backend log: the '$title' window on the taskbar." -ForegroundColor DarkGray
    Write-Host ""

    Push-Location "$ROOT\frontend"
    try {
        # vite.config.ts proxies /api here. A server bound to one LAN address does
        # not answer on localhost, so the proxy must follow the bind.
        $env:CRUCIBLE_API_TARGET = "http://$($script:BrowseHost):$($script:Port)"
        # node + vite.js directly, never `npm run dev -- ...`: when npm resolves to npm.ps1,
        # PowerShell consumes the bare `--` itself, and npm.ps1 re-reads the calling line's
        # source text and Invoke-Expressions it in its own scope, where `$script:VitePort`
        # is unset (StrictMode then throws). --strictPort: fail rather than drift to
        # another install's next port.
        $vite = "$ROOT\frontend\node_modules\vite\bin\vite.js"
        if ($script:BindMode -eq "loopback") {
            node $vite --port $script:VitePort --strictPort
        } else {
            node $vite --host $script:BindHost --port $script:VitePort --strictPort
        }
    } finally {
        # finally, so Ctrl+C on Vite still runs it.
        Pop-Location
        # $env: is the caller's session, not a child scope: do not leave it behind.
        Remove-Item Env:CRUCIBLE_API_TARGET -ErrorAction SilentlyContinue
        # Close the backend window with its whole tree: the reloader and its worker are
        # children of that window's PowerShell, and Stop-Process reaches no children.
        if ($backend -and -not $backend.HasExited) {
            $prevEap = $ErrorActionPreference
            $ErrorActionPreference = "Continue"
            try { & taskkill.exe /PID $backend.Id /T /F 2>$null | Out-Null } finally { $ErrorActionPreference = $prevEap }
        }
    }
}

# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

if ($Command -eq "") {
    Write-Host ""
    Write-Host "=== Crucible ===" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  1) Setup   - First-time install (creates venv, installs deps, builds frontend)"
    Write-Host "  2) Start   - Launch the app (http://localhost:8000 by default)"
    Write-Host "  3) Update  - Pull latest changes and rebuild"
    Write-Host ""
    $choice = Read-Host "Enter choice [1-3]"
    switch ($choice) {
        "1" { $Command = "setup" }
        "2" { $Command = "start" }
        "3" { $Command = "update" }
        default {
            Write-Host "Invalid choice. Run .\manage.ps1 <setup|start|update|dev> [-Lan]" -ForegroundColor Red
            exit 1
        }
    }
    # The same refusal the command-line form gets above: -Lan means nothing to
    # setup or update, and silently ignoring it would hide that.
    if ($script:LanRequested -and $Command -ne "start") {
        Write-Host "-Lan applies to start and dev only." -ForegroundColor Red
        exit 1
    }
}

switch ($Command) {
    "setup"  { Cmd-Setup }
    "start"  { Cmd-Start }
    "update" { Cmd-Update }
    "dev"    { Cmd-Dev }
}
