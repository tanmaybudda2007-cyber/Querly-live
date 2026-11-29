# One-time install of Querly Live on Windows. Open PowerShell and paste:
#
#   irm https://raw.githubusercontent.com/tanmaybudda2007-cyber/Querly-live/main/install.ps1 | iex
#
# It downloads Querly into C:\Users\<you>\querly-live, puts a "Querly Live" icon on the
# desktop, and starts it. After this, just double-click the icon: it updates itself.
# Running it again is safe: your .env (keys) and sessions are never touched.

$Repo   = "tanmaybudda2007-cyber/Querly-live"
$Branch = "main"
$Dest   = Join-Path $env:USERPROFILE "querly-live"

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

function Find-Python {
    foreach ($candidate in @(@("python"), @("py", "-3"))) {
        try {
            $exe = $candidate[0]; $rest = @($candidate | Select-Object -Skip 1)
            $out = & $exe @rest --version 2>&1
            if ($LASTEXITCODE -eq 0 -and "$out" -match "Python 3\.(\d+)") { return $true }
        } catch { }
    }
    return $false
}

Write-Host ""
Write-Host "Querly Live installer" -ForegroundColor Cyan

if (-not (Find-Python)) {
    Write-Host "Python was not found." -ForegroundColor Yellow
    Write-Host "Install Python 3.10 or newer from https://www.python.org/downloads/windows/"
    Write-Host "and tick 'Add python.exe to PATH', then paste the install line again."
    return
}

Write-Host "Downloading the latest version from github.com/$Repo ..."
$zip = Join-Path $env:TEMP "querly-live-install.zip"
$tmp = Join-Path $env:TEMP ("querly-live-" + [guid]::NewGuid().ToString("N"))
Invoke-WebRequest "https://codeload.github.com/$Repo/zip/refs/heads/$Branch" -OutFile $zip -UseBasicParsing
Expand-Archive -Path $zip -DestinationPath $tmp -Force
$inner = Get-ChildItem -Path $tmp -Directory | Select-Object -First 1

# robocopy merges into an existing folder; /XF .env keeps any key already there.
New-Item -ItemType Directory -Force -Path $Dest | Out-Null
robocopy $inner.FullName $Dest /E /XF .env /XD sessions /NFL /NDL /NJH /NJS /NP | Out-Null
if ($LASTEXITCODE -ge 8) { Write-Host "Copying the files failed (robocopy $LASTEXITCODE)." -ForegroundColor Red; return }
Get-ChildItem -Path $Dest -Recurse -File | Unblock-File
Remove-Item $zip, $tmp -Recurse -Force -ErrorAction SilentlyContinue

$desktop = [Environment]::GetFolderPath("Desktop")
$shell = New-Object -ComObject WScript.Shell
$link = $shell.CreateShortcut((Join-Path $desktop "Querly Live.lnk"))
$link.TargetPath = Join-Path $Dest "Querly.bat"
$link.WorkingDirectory = $Dest
$link.Description = "Querly Live - updates itself, then starts"
$link.Save()

Write-Host ""
Write-Host "Installed in $Dest" -ForegroundColor Green
Write-Host "A 'Querly Live' icon is on your desktop. Double-click it any time: it checks for"
Write-Host "updates, then starts. Starting it now..."
Start-Process -FilePath (Join-Path $Dest "Querly.bat") -WorkingDirectory $Dest
