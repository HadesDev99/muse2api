# Muse2API Emergency Local Admin Recovery (Windows PowerShell 5.1 & PowerShell 7+)
# Runs 100% locally on this machine. Zero network calls. Zero external modules.
#
# Usage:
#   .\recover-admin.ps1              Show emergency login key (MUSE2API_KEY) and auth status
#   .\recover-admin.ps1 -Reset       Remove local data\admin_auth.json password file
#   .\recover-admin.ps1 -Dir PATH    Check a specific Muse2API directory
#   .\recover-admin.ps1 -NoCopy      Print key without copying to clipboard

param(
    [switch]$Reset,
    [string]$Dir = "",
    [switch]$NoCopy,
    [switch]$Help
)

$ErrorActionPreference = "SilentlyContinue"

if ($Help) {
    Write-Host "Muse2API Local Admin Recovery (100% local, zero network access)"
    Write-Host ""
    Write-Host "Options:"
    Write-Host "  -Reset       Delete local data\admin_auth.json to reset admin password"
    Write-Host "  -Dir PATH    Inspect a specific Muse2API directory"
    Write-Host "  -NoCopy      Print key without copying to clipboard"
    Write-Host "  -Help        Show this help message"
    return
}

function Read-DotEnvValue {
    param([string]$FilePath, [string]$KeyName)
    if (-not (Test-Path -LiteralPath $FilePath -PathType Leaf)) { return "" }
    $found = ""
    $lines = [System.IO.File]::ReadAllLines($FilePath, [System.Text.Encoding]::UTF8)
    foreach ($raw in $lines) {
        $line = $raw.Trim()
        if (-not $line -or $line.StartsWith("#")) { continue }
        if ($line.StartsWith("export ")) { $line = $line.Substring(7).Trim() }
        $eq = $line.IndexOf("=")
        if ($eq -lt 1) { continue }
        $k = $line.Substring(0, $eq).Trim()
        if ($k -ne $KeyName) { continue }
        $v = $line.Substring($eq + 1).Trim()
        if ($v.Length -ge 2) {
            if (($v.StartsWith('"') -and $v.EndsWith('"')) -or ($v.StartsWith("'") -and $v.EndsWith("'"))) {
                $v = $v.Substring(1, $v.Length - 2)
            }
        }
        $found = $v
    }
    return $found
}

function Get-AuthFileStatus {
    param([string]$AuthPath)
    if (-not $AuthPath -or -not (Test-Path -LiteralPath $AuthPath -PathType Leaf)) {
        return "Not configured"
    }
    try {
        $raw = [System.IO.File]::ReadAllText($AuthPath, [System.Text.Encoding]::UTF8)
        $obj = ConvertFrom-Json $raw
        if ($null -ne $obj.PSObject.Properties["no_auth"] -and [bool]$obj.no_auth) {
            return "Passwordless local mode (no_auth)"
        }
        if ($null -ne $obj.PSObject.Properties["password_hash"] -and [string]$obj.password_hash) {
            return "Admin password configured"
        }
    } catch {
        return "Unreadable admin_auth.json"
    }
    return "Not configured"
}

$script:SeenDirs = @{}
$script:FoundCount = 0
$script:FirstKey = ""
$script:ResetCount = 0
$script:EnvPwWarn = $false

function Record-Key {
    param([string]$KeyVal)
    if ($KeyVal -and $KeyVal -ne "m2a_your_secret_admin_key_here" -and -not $script:FirstKey) {
        $script:FirstKey = $KeyVal
    }
}

function Inspect-MuseDir {
    param([string]$Label, [string]$TargetDir)
    if (-not $TargetDir) { return }
    if (-not (Test-Path -LiteralPath $TargetDir -PathType Container)) { return }

    try {
        $real = (Resolve-Path -LiteralPath $TargetDir).Path
    } catch {
        $real = $TargetDir
    }
    $norm = $real.ToLowerInvariant().TrimEnd('\', '/')
    if ($script:SeenDirs.ContainsKey($norm)) { return }
    $script:SeenDirs[$norm] = $true

    $envFile = ""
    $candDotEnv = Join-Path $real ".env"
    $candPlainEnv = Join-Path $real "env"
    if (Test-Path -LiteralPath $candDotEnv -PathType Leaf) {
        $envFile = $candDotEnv
    } elseif (Test-Path -LiteralPath $candPlainEnv -PathType Leaf) {
        $envFile = $candPlainEnv
    }

    $authFile = ""
    $candDataAuth = Join-Path (Join-Path $real "data") "admin_auth.json"
    $candRootAuth = Join-Path $real "admin_auth.json"
    if (Test-Path -LiteralPath $candDataAuth -PathType Leaf) {
        $authFile = $candDataAuth
    } elseif (Test-Path -LiteralPath $candRootAuth -PathType Leaf) {
        $authFile = $candRootAuth
    }

    $apiKey = ""
    $adminPw = ""
    $noAuthEnv = ""
    if ($envFile) {
        $apiKey = Read-DotEnvValue $envFile "MUSE2API_KEY"
        $adminPw = Read-DotEnvValue $envFile "MUSE2API_ADMIN_PASSWORD"
        $noAuthEnv = Read-DotEnvValue $envFile "MUSE2API_ADMIN_NO_AUTH"
    }

    if (-not $apiKey -and -not $adminPw -and -not $authFile) { return }

    $script:FoundCount += 1
    $status = Get-AuthFileStatus $authFile

    Write-Host ""
    Write-Host ("[{0}] {1}" -f $script:FoundCount, $Label)
    Write-Host ("    Directory:      {0}" -f $real)
    if ($authFile) {
        Write-Host ("    Auth status:    {0} ({1})" -f $status, $authFile)
    } else {
        Write-Host ("    Auth status:    {0}" -f $status)
    }
    if ($apiKey) {
        Write-Host ("    MUSE2API_KEY:   {0}" -f $apiKey)
        if ($apiKey -eq "m2a_your_secret_admin_key_here") {
            Write-Host "    Note:           This looks like the placeholder value from .env.example"
        }
        Record-Key $apiKey
    } else {
        Write-Host "    MUSE2API_KEY:   (not set in .env)"
    }
    if ($adminPw) {
        Write-Host ("    Admin env pass: {0}" -f $adminPw)
        $script:EnvPwWarn = $true
    }
    if ($noAuthEnv -eq "1" -or $noAuthEnv -eq "true") {
        Write-Host ("    Env mode:       MUSE2API_ADMIN_NO_AUTH={0}" -f $noAuthEnv)
    }

    if ($Reset -and $authFile) {
        Remove-Item -LiteralPath $authFile -Force
        $script:ResetCount += 1
        Write-Host ("    Reset action:   Removed {0}" -f $authFile)
    }
}

function Inspect-DockerContainers {
    $dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
    if (-not $dockerCmd) { return }
    $rows = & docker ps -a --format "{{.Names}}`t{{.Image}}`t{{.State}}" 2>$null
    if (-not $rows) { return }

    foreach ($row in $rows) {
        $parts = $row -split "`t"
        if ($parts.Count -lt 3) { continue }
        $cname = $parts[0]
        $cimage = $parts[1]
        $cstate = $parts[2]
        $low = ($cname + " " + $cimage).ToLowerInvariant()
        if ($low.Contains("muse-api-bot") -or -not $low.Contains("muse2api")) { continue }

        $envLines = & docker inspect --format "{{range .Config.Env}}{{println .}}{{end}}" $cname 2>$null
        $ckey = ""
        $cpw = ""
        $cnoauth = ""
        foreach ($ln in $envLines) {
            if ($ln.StartsWith("MUSE2API_KEY=")) { $ckey = $ln.Substring(13) }
            elseif ($ln.StartsWith("MUSE2API_ADMIN_PASSWORD=")) { $cpw = $ln.Substring(24) }
            elseif ($ln.StartsWith("MUSE2API_ADMIN_NO_AUTH=")) { $cnoauth = $ln.Substring(23) }
        }
        $mountSrc = (& docker inspect --format '{{range .Mounts}}{{if eq .Destination "/app/data"}}{{.Source}}{{end}}{{end}}' $cname 2>$null)
        if ($mountSrc) { $mountSrc = $mountSrc.Trim() }

        $script:FoundCount += 1
        Write-Host ""
        Write-Host ("[Docker] Container: {0} (state: {1})" -f $cname, $cstate)
        if ($mountSrc) { Write-Host ("    Data mount:     {0}" -f $mountSrc) }
        if ($ckey) {
            Write-Host ("    MUSE2API_KEY:   {0}" -f $ckey)
            Record-Key $ckey
        } else {
            Write-Host "    MUSE2API_KEY:   (empty)"
        }
        if ($cpw) { Write-Host ("    Admin env pass: {0}" -f $cpw) }
        if ($cnoauth -eq "1" -or $cnoauth -eq "true") {
            Write-Host ("    Env mode:       MUSE2API_ADMIN_NO_AUTH={0}" -f $cnoauth)
        }

        if ($Reset) {
            $hostAuth = if ($mountSrc) { Join-Path $mountSrc "admin_auth.json" } else { "" }
            if ($hostAuth -and (Test-Path -LiteralPath $hostAuth -PathType Leaf)) {
                Remove-Item -LiteralPath $hostAuth -Force
                $script:ResetCount += 1
                Write-Host ("    Reset action:   Removed {0}" -f $hostAuth)
            } elseif ($cstate -eq "running") {
                & docker exec $cname rm -f /app/data/admin_auth.json 2>$null
                if ($LASTEXITCODE -eq 0) {
                    $script:ResetCount += 1
                    Write-Host ("    Reset action:   Removed /app/data/admin_auth.json inside container {0}" -f $cname)
                }
            }
            Write-Host ("    Next step:      Run 'docker restart {0}' if the container is running" -f $cname)
        }
    }
}

Write-Host "=== Muse2API Local Admin Recovery ==="
Write-Host "Scope: local machine only (no data is sent anywhere)."

if ($Dir) {
    Inspect-MuseDir "Custom directory" $Dir
} else {
    if ($env:MUSE2API_HOME) { Inspect-MuseDir "MUSE2API_HOME" $env:MUSE2API_HOME }
    if ($env:MUSE2API_DATA_DIR) {
        Inspect-MuseDir "MUSE2API_DATA_DIR" $env:MUSE2API_DATA_DIR
        $parent = Split-Path -Parent $env:MUSE2API_DATA_DIR
        if ($parent) { Inspect-MuseDir "MUSE2API_DATA_DIR parent" $parent }
    }
    Inspect-MuseDir "Current directory" (Get-Location).Path
    Inspect-MuseDir "Local backend folder" (Join-Path (Get-Location).Path "muse-api-backend")

    if ($env:APPDATA) {
        Inspect-MuseDir "Desktop App (Windows)" (Join-Path $env:APPDATA "com.muse2api.desktop")
    }
    if ($env:LOCALAPPDATA) {
        Inspect-MuseDir "Desktop App (Windows Local)" (Join-Path $env:LOCALAPPDATA "com.muse2api.desktop")
    }
    if ($HOME) {
        Inspect-MuseDir "Desktop App (macOS)" (Join-Path (Join-Path (Join-Path $HOME "Library") "Application Support") "com.muse2api.desktop")
        Inspect-MuseDir "Desktop App (Linux)" (Join-Path (Join-Path (Join-Path $HOME ".local") "share") "com.muse2api.desktop")
        Inspect-MuseDir "Home install" (Join-Path $HOME "muse2api")
    }
    Inspect-MuseDir "System install (C:\muse2api)" "C:\muse2api"
    Inspect-DockerContainers
}

if ($script:FoundCount -eq 0) {
    Write-Host ""
    Write-Host "No local Muse2API installation was found in standard paths."
    Write-Host "Tip: pass your install folder explicitly with: -Dir C:\path\to\muse2api"
    return
}

Write-Host ""
Write-Host "=== How to unlock /admin ==="
if ($script:FirstKey) {
    if (-not $NoCopy -and -not $env:SSH_CONNECTION) {
        try {
            Set-Clipboard -Value $script:FirstKey
            Write-Host "Copied MUSE2API_KEY to your clipboard."
        } catch {}
    }
    Write-Host "1. Open /admin and paste MUSE2API_KEY directly into the Password field (no restart needed)."
    Write-Host "2. Go to Settings > Admin Password, paste MUSE2API_KEY into Current password, and set a new password (or enable passwordless local mode)."
} else {
    Write-Host "1. No MUSE2API_KEY was found. Run with -Reset to remove data\admin_auth.json, then restart Muse2API."
}

if ($Reset) {
    if ($script:ResetCount -gt 0) {
        Write-Host "3. Password file removed. Restart Muse2API to return to the initial setup screen."
    }
    if ($script:EnvPwWarn) {
        Write-Host "Note: MUSE2API_ADMIN_PASSWORD is still set in .env; clear it if you want a blank setup."
    }
}
